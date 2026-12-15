"""Extract searchable WordprocessingML body text entirely in memory."""
from io import BytesIO, StringIO
import stat
import struct
import unicodedata
from urllib.parse import unquote
from xml.parsers import expat
import zipfile
import zlib


_MAX_INPUT = 16 << 20
_MAX_XML = 16 << 20
_MAX_CHARS = 2_000_000
_BODY = 'word/document.xml'
_NAMESPACES = ('http://schemas.openxmlformats.org/wordprocessingml/2006/main|',
               'http://purl.oclc.org/ooxml/wordprocessingml/main|')


def _require(ok):
    if not ok:
        raise ValueError('Unsupported Word document')


def _document(data):
    # Bound the central directory before ZipFile constructs ZipInfo objects.
    # Only ordinary, single-disk archives are accepted. Never extract a path.
    _require(type(data) is bytes and 22 <= len(data) <= _MAX_INPUT and data.startswith(b'PK\x03\x04'))
    end = data.rfind(b'PK\x05\x06', -65557)
    _require(end >= 0)
    disk, first, n, total, size, start, comment = struct.unpack_from('<4H2IH', data, end + 4)
    _require(not disk and not first and 0 < n == total <= 2048 and size <= 1024**2
             and start + size == end and end + 22 + comment == len(data))

    with zipfile.ZipFile(BytesIO(data)) as archive:
        entries = sorted(archive.infolist(), key=lambda i: i.header_offset)
        _require(len(entries) == n and sum(i.file_size for i in entries) <= 128 << 20)
        seen = set()
        cursor = 0
        body = None
        for info in entries:
            name = info.filename
            key = unicodedata.normalize('NFKC', unquote(name, errors='strict')).casefold()
            parts = key.removesuffix('/').split('/')
            _require(name == info.orig_filename and len(name) <= 512 and key.isprintable()
                     and key not in seen and not {'', '.', '..'}.intersection(parts)
                     and not any(c in key for c in ('\\', ':', '%'))
                     and parts[-1] not in ('vbaproject.bin', 'encryptioninfo', 'encryptedpackage'))
            seen.add(key)
            kind = stat.S_IFMT(info.external_attr >> 16)
            _require(kind in (0, stat.S_IFREG, stat.S_IFDIR)
                     and info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                     and not info.flag_bits & ~0x080e and not info.volume)
            # Validate local headers too. Reject inconsistent encryption flags,
            # overlapping entries, truncated payloads and hidden extra records.
            _require(info.header_offset == cursor and data[cursor:cursor+4] == b'PK\x03\x04')
            flags, method = struct.unpack_from('<HH', data, cursor + 6)
            crc, packed, raw, nlen, extra = struct.unpack_from('<IIIHH', data, cursor + 14)
            cursor += 30
            _require(flags == info.flag_bits and method == info.compress_type
                     and data[cursor:cursor+nlen] == name.encode('utf-8' if flags & 0x800 else 'cp437'))
            pos = cursor + nlen + extra
            cursor = pos + info.compress_size
            _require(cursor <= start and (method or info.file_size == info.compress_size))
            if flags & 8:  # Streaming ZIP writer: sizes and CRC follow the compressed content.
                if data[cursor:cursor+4] == b'PK\x07\x08':
                    cursor += 4
                crc, packed, raw = struct.unpack_from('<III', data, cursor)
                cursor += 12
            _require((crc, packed, raw) == (info.CRC, info.compress_size, info.file_size))
            if name == _BODY:
                _require(0 < raw <= _MAX_XML and kind != stat.S_IFDIR)
                body = (pos, info)
        _require(cursor == start and body is not None)

    # Inflate only the main part, independently bounding actual output even if
    # the ZIP directory lies about its length. No relationship targets are read.
    pos, info = body
    payload = data[pos:pos + info.compress_size]
    if info.compress_type == zipfile.ZIP_DEFLATED:
        stream = zlib.decompressobj(-15)
        payload = stream.decompress(payload, info.file_size + 1)
        _require(stream.eof and not stream.unused_data)
    _require(len(payload) == info.file_size and zlib.crc32(payload) == info.CRC)
    return payload


def _parse(xml):
    parser = expat.ParserCreate(namespace_separator='|')
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    text = StringIO()
    stack = []
    namespace = ''
    body = paragraph = False
    skipped = nodes = 0

    def reject(*args):
        raise ValueError('Unsupported XML declaration')

    def append(value):
        _require(text.tell() + len(value) <= _MAX_CHARS)
        text.write(value)

    def enter(tag, attrs):
        nonlocal namespace, body, paragraph, skipped, nodes
        nodes += 1
        _require(nodes <= 600000 and len(stack) < 128)
        if not stack:
            namespace = next(ns for ns in _NAMESPACES if tag == ns + 'document')
        name = tag[len(namespace):] if tag.startswith(namespace) else ''
        stack.append(name)
        if name == 'body':
            _require(len(stack) == 2 and not body)
            body = True
        if skipped or len(stack) < 3 or stack[1] != 'body':
            return
        if name in ('del', 'moveFrom'):
            skipped = len(stack)
        elif name == 'vanish' and attrs.get(namespace + 'val') not in ('0', 'false', 'off'):
            if stack[-3:-1] == ['r', 'rPr']:
                skipped = len(stack) - 2
        elif name == 'p':
            if paragraph:
                append('\n')
            paragraph = True
        elif name in ('br', 'cr'):
            append('\n')
        elif name == 'tab':
            append('\t')
        elif name == 'noBreakHyphen':
            append('-')

    def leave(tag):
        nonlocal skipped
        if len(stack) == skipped:
            skipped = 0
        stack.pop()

    def characters(value):
        if not skipped and len(stack) >= 3 and stack[1] == 'body' and stack[-1] == 't':
            append(value)

    parser.StartDoctypeDeclHandler = parser.EntityDeclHandler = parser.ExternalEntityRefHandler = reject
    parser.StartElementHandler = enter
    parser.EndElementHandler = leave
    parser.CharacterDataHandler = characters
    parser.Parse(xml, True)
    _require(body)
    return text.getvalue()


def read_docx(data: bytes) -> str:
    """Return body text or raise ValueError, with no partial documents or parser diagnostics."""
    try:
        return _parse(_document(data))
    except Exception:
        raise ValueError('Invalid, unsafe or oversized DOCX') from None
