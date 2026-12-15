"""Synthetic, in-memory Word archives only."""
from io import BytesIO
import stat
import struct
import unittest
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED, ZIP_STORED

import docx_text as d


_W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
_STRICT = 'http://purl.oclc.org/ooxml/wordprocessingml/main'


def document(content, namespace=_W):
    return (f'<w:document xmlns:w="{namespace}"><w:body>{content}</w:body></w:document>')


def package(xml, extra=(), compression=ZIP_DEFLATED, stream=BytesIO):
    output = stream()
    with ZipFile(output, 'w', compression=compression) as archive:
        archive.writestr('word/document.xml', xml)
        for name in extra:
            archive.writestr(name, 'irrelevant')
    return output.getvalue()


class DocxTest(unittest.TestCase):
    def setUp(self):
        self.xml = document('<w:p><w:r><w:t>正文</w:t></w:r></w:p>')
        self.sample = package(self.xml)

    def test_runs_paragraphs_and_tables(self):
        xml = document('''<w:p><w:r><w:t>会</w:t></w:r><w:r><w:rPr><w:b/></w:rPr>
            <w:t>议</w:t><w:tab/><w:t xml:space="preserve"> 纪要&amp;计划</w:t></w:r>
            <w:hyperlink><w:r><w:t>链接</w:t></w:r></w:hyperlink></w:p>
            <w:tbl><w:tr><w:tc><w:p><w:r><w:t>甲</w:t></w:r></w:p></w:tc>
            <w:tc><w:p><w:r><w:t>乙</w:t><w:br/><w:t>丙</w:t><w:cr/><w:t>丁</w:t>
            </w:r></w:p></w:tc></w:tr></w:tbl>''')
        files = ['[Content_Types].xml', '_rels/.rels', 'word/_rels/document.xml.rels',
                 'word/comments.xml', 'word/header1.xml', 'word/media/image1.png']
        self.assertEqual(d.read_docx(package(xml, files)), '会议\t 纪要&计划链接\n甲\n乙\n丙\n丁')

    def test_strict_utf16_empty_and_revisions(self):
        xml = document('''<w:p><w:r><w:instrText>field</w:instrText></w:r>
            <w:del><w:r><w:t>已删</w:t></w:r></w:del>
            <w:r><w:rPr><w:vanish/></w:rPr><w:t>隐藏</w:t></w:r>
            <w:ins><w:r><w:t>新</w:t><w:noBreakHyphen/><w:t>增</w:t></w:r></w:ins>
            </w:p>''', _STRICT)
        self.assertEqual(d.read_docx(package(xml.encode('utf-16'), compression=ZIP_STORED)), '新-增')
        self.assertEqual(d.read_docx(package(document(''))), '')

    def test_streaming_writer(self):
        class Streaming(BytesIO):
            def seek(self, *args):
                raise OSError
        self.assertEqual(d.read_docx(package(self.xml, ['word/styles.xml'], stream=Streaming)), '正文')

    def test_malformed_and_external_entities(self):
        for xml in ('<not-word/>', f'<w:document xmlns:w="{_W}"/>', '<w:t>', document('<x>'),
                    document('<i>'*130 + '</i>'*130), '<!DOCTYPE foo>' + self.xml,
                    '<!DOCTYPE foo [<!ENTITY evil SYSTEM "file:///not-read">]>' + self.xml.replace('正文', '&evil;'),
                    '<!DOCTYPE foo [<!ENTITY many "replication">]>' + self.xml.replace('正文', '&many;')):
            for encoding in ('utf-8', 'utf-16'):
                with self.subTest(encoding=encoding), self.assertRaises(ValueError):
                    d.read_docx(package(xml.encode(encoding)))

    def test_reject_non_documents_invalid_names_and_links(self):
        link = ZipInfo('word/redirect')
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for name in ('/abs', '../bad', r'word\bad', 'word/%2e%2e/file.xml', 'word//bad',
                     'C:/bad', 'WORD/DOCUMENT.xml', 'word/vbaProject.bin', link):
            with self.subTest(name=str(name)), self.assertRaises(ValueError):
                d.read_docx(package(self.xml, [name]))
        for data in (None, 'str', b'not-zip', self.sample[:-1], b'junk'+self.sample,
                     self.sample.replace(b'word/document.xml', b'word/document.txt')):
            with self.assertRaisesRegex(ValueError, '^Invalid, unsafe or oversized DOCX$'):
                d.read_docx(data)

    def test_invalid_directory_encryption_and_crc(self):
        central = self.sample.index(b'PK\x01\x02')
        for offset in (6, central + 8, 30 + len('word/document.xml'), central + 42):
            changed = bytearray(self.sample)
            changed[offset] ^= 1
            with self.subTest(offset=offset), self.assertRaises(ValueError):
                d.read_docx(bytes(changed))
        # Fabricate matching size and CRC declarations. More bytes decompress
        # than the header permits, which must not silently truncate the output.
        changed = bytearray(self.sample)
        for off in (22, central + 24):
            struct.pack_into('<I', changed, off, 1)
        with self.assertRaises(ValueError):
            d.read_docx(bytes(changed))

    def test_budgets(self):
        for key in ('_MAX_INPUT', '_MAX_XML', '_MAX_CHARS'):
            with self.subTest(key=key), patch.object(d, key, 1), self.assertRaises(ValueError):
                d.read_docx(self.sample)
        with self.assertRaises(ValueError):
            d.read_docx(package(document('<w:t>' + '汉' * (d._MAX_CHARS + 1) + '</w:t>')))
        with self.assertRaises(ValueError):
            d.read_docx(package(b'A' * (d._MAX_XML + 1)))


if __name__ == '__main__':
    unittest.main()
