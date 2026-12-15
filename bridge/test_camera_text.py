"""Native OCR and rotation against synthetic JPEGs only. Builds are temporary."""
import asyncio
import base64
from contextlib import redirect_stdout
import io
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
import wave

import camera_text
import install_local

# No Pillow or camera access. Draw into memory, physically rotating the pixels
# so orientation fallback is exercised even when the JPEG has no EXIF metadata.
FIXTURE = r'''
import AppKit
import CoreText
import ImageIO
for turn in [1, -1, 0, 2, 3, 4] {
    let width = turn == 4 ? 2050 : 720
    let context = CGContext(data:nil, width:width, height:720, bitsPerComponent:8, bytesPerRow:0,
                            space:CGColorSpaceCreateDeviceRGB(), bitmapInfo:CGImageAlphaInfo.noneSkipLast.rawValue)!
    context.setFillColor(gray:1, alpha:1)
    context.fill(CGRect(x:0, y:0, width:width, height:720))
    if turn < 3 {
        context.translateBy(x:360,y:360)
        context.rotate(by:CGFloat(turn) * .pi / 2)
        let attrs: [NSAttributedString.Key:Any] = [.font:NSFont(name:"PingFangSC-Regular",size:52)!,
                                                  .foregroundColor:NSColor.black]
        for (i, text) in ["视觉测试 5817", "Camera SAMPLE"].enumerated() {
            let line = CTLineCreateWithAttributedString(NSAttributedString(string:text, attributes:attrs))
            context.textPosition = CGPoint(x:-220, y:50 - i*100)
            CTLineDraw(line, context)
        }
    }
    let bitmap = NSBitmapImageRep(cgImage:context.makeImage()!)
    let data = bitmap.representation(using:.jpeg, properties:[.compressionFactor:0.9])!
    FileHandle.standardOutput.write(data.base64EncodedData())
    FileHandle.standardOutput.write(Data([10]))
}

// Raw image is red / green above blue / yellow. Include a misleading EXIF
// orientation and an identifiable test-only tag, neither of which should survive.
let chart = CGContext(data:nil, width:160, height:96, bitsPerComponent:8, bytesPerRow:0,
                      space:CGColorSpaceCreateDeviceRGB(), bitmapInfo:CGImageAlphaInfo.noneSkipLast.rawValue)!
for (i, color) in [NSColor.red, .green, .blue, .yellow].enumerated() {
    chart.setFillColor(color.cgColor)
    chart.fill(CGRect(x:i%2 * 80, y:(1-i/2) * 48, width:80, height:48))
}
let data = NSMutableData()
let dest = CGImageDestinationCreateWithData(data, "public.jpeg" as CFString, 1, nil)!
let props: [CFString:Any] = [kCGImagePropertyOrientation:6,
                             kCGImagePropertyTIFFDictionary:[kCGImagePropertyTIFFArtist:"test-camera-artist"]]
CGImageDestinationAddImage(dest, chart.makeImage()!, props as CFDictionary)
precondition(CGImageDestinationFinalize(dest))
FileHandle.standardOutput.write((data as Data).base64EncodedData())
'''

SAMPLE_PIXELS = r'''
import AppKit
let bitmap = NSBitmapImageRep(data:FileHandle.standardInput.readDataToEndOfFile())!
let w = bitmap.pixelsWide, h = bitmap.pixelsHigh
print(w, h)
for y in [h/4, 3*h/4] {
    for x in [w/4, 3*w/4] {
        let rgb = bitmap.colorAt(x:x, y:y)!.usingColorSpace(.sRGB)!
        print([rgb.redComponent, rgb.greenComponent, rgb.blueComponent].map {
            $0 > 0.8 ? "1" : ($0 < 0.2 ? "0" : "?")
        }.joined())
    }
}
'''


class CameraTextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        space = tempfile.TemporaryDirectory()
        cls.addClassCleanup(space.cleanup)
        cls.base = Path(space.name).resolve()
        camera_text.build_camera_text(cls.base)
        cls.enterClassContext(patch.object(camera_text, 'READER', cls.base / 'CameraText'))
        data = subprocess.check_output(['/usr/bin/swift', '-'], input=FIXTURE.encode(),
                                       cwd=cls.base, timeout=75)
        cls.images = [base64.b64decode(line, validate=True) for line in data.splitlines()]
        cls.chart = cls.images.pop()
        assert len(cls.images) == 6

    def test_four_physical_orientations_and_blank(self):
        for i, image in enumerate(self.images[:4]):
            with self.subTest(turn=i):
                text = asyncio.run(camera_text.recognize(image))
                self.assertIn('5817', text)
                self.assertIn('测试', text)
                self.assertIn('SAMPLE', text.upper())
        self.assertIn('没有看清文字', asyncio.run(camera_text.recognize(self.images[4])))
        self.assertEqual(list(self.base.iterdir()), [camera_text.READER])

    def test_upright_rotates_pixels_counterclockwise_and_strips_metadata(self):
        self.assertIn(b'Exif\0\0', self.chart)
        self.assertIn(b'test-camera-artist', self.chart)
        upright = camera_text._upright(self.chart)
        self.assertLessEqual(len(upright), 1024 * 1024)
        self.assertNotIn(b'Exif\0\0', upright)
        self.assertNotIn(b'test-camera-artist', upright)
        pixels = subprocess.check_output(['/usr/bin/swift', '-e', SAMPLE_PIXELS],
                                         input=upright, cwd=self.base, timeout=75)
        # Top left to bottom right after rotation: green / yellow, red / blue.
        self.assertEqual(pixels.splitlines(), [b'96 160', b'010', b'110', b'100', b'001'])
        self.assertEqual(list(self.base.iterdir()), [camera_text.READER])

    def test_invalid_frames_and_pixel_limit(self):
        for image in (b'', b'not a JPEG', b'\xff\xd8\xffbroken\xff\xd9',
                      self.images[0][:-2], self.images[5],
                      b'\xff\xd8\xff' + bytes(camera_text.MAX_JPEG) + b'\xff\xd9'):
            with self.assertRaises(ValueError):
                asyncio.run(camera_text.recognize(image))
            with self.assertRaises(ValueError):
                camera_text._upright(image)


class InstallerTests(unittest.TestCase):
    """Only a temporary fake service directory and fake launch hook are used."""
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(redirect_stdout(io.StringIO()))
        self.launch = Mock()
        for name in install_local.CORE:
            (self.state / name).write_text('# previous version\n')
        (self.state / 'unrelated').write_bytes(b'unchanged')
        self.tts = self.state / 'jesnieco-tts'
        for name in ('.', 'env', 'env/bin', 'model', 'model/speech_tokenizer'):
            (self.tts / name).mkdir(mode=0o700)
        for name in ('env/bin/python', 'model/model.safetensors', 'model/config.json',
                     'model/speech_tokenizer/model.safetensors', 'model/speech_tokenizer/config.json',
                     'model/tokenizer_config.json', 'model/vocab.json', 'model/merges.txt'):
            path = self.tts / name
            path.write_text('{"tts_model_type":"base"}' if name == 'model/config.json' else 'fixture')
            path.chmod(0o700 if name == 'env/bin/python' else 0o600)
        with wave.open(str(self.tts / 'reference.wav'), 'wb') as sample:
            sample.setparams((1, 2, 24000, 0, 'NONE', ''))
            sample.writeframes(bytes(480))
        (self.tts / 'reference.wav').chmod(0o600)
        (self.tts / 'reference.txt').write_text('合成测试')
        (self.tts / 'reference.txt').chmod(0o600)
        hashes = {str(p.relative_to(self.tts)): hashlib.sha256(p.read_bytes()).hexdigest()
                  for p in self.tts.rglob('*') if p.is_file()}
        (self.tts / 'manifest.json').write_text(json.dumps({'sha256': hashes}))
        (self.tts / 'manifest.json').chmod(0o600)

        def fake_build(stage):
            (stage / 'CameraText').write_bytes(b'simulated binary')

        self.build = self.enterContext(patch.object(install_local, 'build_camera_text', side_effect=fake_build))

    def assert_previous(self):
        self.assertEqual(install_local.components(self.state), set(install_local.CORE))
        for name in install_local.CORE:
            self.assertEqual((self.state / name).read_text(), '# previous version\n')
        self.assertEqual((self.state / 'unrelated').read_bytes(), b'unchanged')

    def test_update_and_explicit_rollback_only_replace_code(self):
        with self.assertRaises(ValueError):
            install_local.install(self.state, self.launch)
        with self.assertRaises(ValueError):
            install_local.install(self.state, self.launch, rollback='../outside')
        self.launch.assert_not_called()
        install_local.install(self.state, self.launch, update=True)
        self.assertEqual(install_local.components(self.state), set(install_local.FILES))
        backup, = self.state.glob('bridge-rollback-*')
        self.assertEqual({p.name for p in backup.iterdir()}, set(install_local.CORE))
        install_local.install(self.state, self.launch, rollback=backup.name)
        self.assert_previous()
        self.build.assert_called_once()
        self.assertEqual(self.launch.call_count, 2)

    def test_camera_bridge_is_upgradable_and_can_be_restored(self):
        for name in set(install_local.CAMERA) - set(install_local.CORE):
            (self.state / name).write_bytes(b'# camera release')
        install_local.install(self.state, self.launch, update=True)
        backup, = self.state.glob('bridge-rollback-*')
        self.assertEqual(install_local.components(self.state), set(install_local.FILES))
        install_local.install(self.state, self.launch, rollback=backup.name)
        self.assertEqual(install_local.components(self.state), set(install_local.CAMERA))
        self.assertEqual((self.state / 'CameraText').read_bytes(), b'# camera release')
        self.assertEqual((self.state / 'unrelated').read_bytes(), b'unchanged')

    def test_upgrade_and_restore_without_replacing_model_settings(self):
        for name in set(install_local.PRE_CONFIG) - set(install_local.CORE):
            (self.state / name).write_bytes(b'# previous release')
        settings = self.state / 'models.json'
        settings.write_bytes(b'{"asr":"test-a","vision":"test-v"}')
        settings.chmod(0o600)
        install_local.install(self.state, self.launch, update=True)
        backup, = self.state.glob('bridge-rollback-*')
        self.assertEqual(install_local.components(self.state), set(install_local.FILES))
        self.assertEqual({p.name for p in backup.iterdir()}, set(install_local.PRE_CONFIG))
        install_local.install(self.state, self.launch, rollback=backup.name)
        self.assertEqual(install_local.components(self.state), set(install_local.PRE_CONFIG))
        self.assertEqual(settings.read_bytes(), b'{"asr":"test-a","vision":"test-v"}')

    def test_compile_and_launch_failures_preserve_previous_code(self):
        self.build.side_effect = RuntimeError
        with self.assertRaises(RuntimeError):
            install_local.install(self.state, self.launch, update=True)
        self.assert_previous()
        self.launch.assert_not_called()
        self.build.side_effect = lambda stage: (stage / 'CameraText').write_bytes(b'simulated binary')
        self.launch.side_effect = RuntimeError
        with self.assertRaises(RuntimeError):
            install_local.install(self.state, self.launch, update=True)
        self.assert_previous()

    def test_team_upgrade_and_rollback_do_not_depend_on_old_tts_assets(self):
        for name in set(install_local.TEAM) - set(install_local.CORE):
            (self.state / name).write_bytes(b'# team release')
        before = {name: (self.state / name).read_bytes() for name in install_local.TEAM}
        install_local.install(self.state, self.launch, update=True)
        old, = self.state.glob('bridge-rollback-*')
        self.assertEqual({p.name for p in old.iterdir()}, set(install_local.TEAM))
        self.assertEqual(install_local.components(self.state), set(install_local.FILES))
        for name in ('jesnieco_tts.py', 'tts_worker.py'):
            self.assertEqual((self.state / name).read_bytes(), (install_local.BASE / name).read_bytes())
        saved = self.tts.rename(self.state / 'offline')
        install_local.install(self.state, self.launch, rollback=old.name)
        self.assertEqual(install_local.components(self.state), set(install_local.TEAM))
        for name, data in before.items():
            self.assertEqual((self.state / name).read_bytes(), data)
        new, = set(self.state.glob('bridge-rollback-*')) - {old}
        self.assertEqual({p.name for p in new.iterdir()}, set(install_local.FILES))
        with self.assertRaises(ValueError):
            install_local.install(self.state, self.launch, rollback=new.name)
        self.assertEqual(self.launch.call_count, 2)
        saved.rename(self.tts)
        install_local.install(self.state, self.launch, rollback=new.name)
        self.assertEqual(install_local.components(self.state), set(install_local.FILES))

    def test_reference_cannot_be_substituted(self):
        for name in ('reference.txt', 'reference.wav', 'model/model.safetensors'):
            file = self.tts / name
            original = file.read_bytes()
            file.write_bytes(original[:-1] + b'!')
            with self.assertRaises(ValueError):
                install_local.install(self.state, self.launch, update=True)
            file.write_bytes(original)
        self.launch.assert_not_called()
        self.assert_previous()

    def test_tts_preflight_rejects_missing_unsafe_or_incompatible_assets(self):
        for name in ('env/bin/python', 'model', 'model/speech_tokenizer/model.safetensors', 'reference.txt', 'reference.wav'):
            with self.subTest(name=name):
                path = self.tts / name
                saved = path.rename(self.state / 'fixture')
                with self.assertRaises(ValueError):
                    install_local.install(self.state, self.launch, update=True)
                path.symlink_to(saved)
                with self.assertRaises(ValueError):
                    install_local.install(self.state, self.launch, update=True)
                path.unlink()
                saved.rename(path)
        for name, mode in [('env/bin/python', 0o600), ('reference.txt', 0o644), ('reference.wav', 0o644)]:
            path = self.tts / name
            previous = path.stat().st_mode
            path.chmod(mode)
            with self.assertRaises(PermissionError):
                install_local.install(self.state, self.launch, update=True)
            path.chmod(previous)
        wav = self.tts / 'reference.wav'
        reference = wav.read_bytes()
        for invalid in (b'not a wave', reference[:-2]):
            wav.write_bytes(invalid)
            with self.assertRaises(ValueError):
                install_local.install(self.state, self.launch, update=True)
        wav.write_bytes(reference)
        (self.tts / 'model/config.json').write_text('{}')
        with self.assertRaises(ValueError):
            install_local.install(self.state, self.launch, update=True)
        self.assert_previous()
        self.launch.assert_not_called()
        self.build.assert_not_called()
        self.assertFalse(list(self.state.glob('bridge-rollback-*')))

    def test_partial_tts_manifest_is_not_a_legacy_release(self):
        for name in (set(install_local.TEAM) - set(install_local.CORE)) | {'tts_worker.py'}:
            (self.state / name).write_bytes(b'# partial')
        with self.assertRaises(ValueError):
            install_local.install(self.state, self.launch, update=True)
        self.launch.assert_not_called()

    def test_partial_publication_rolls_back(self):
        replace = install_local.os.replace

        def interrupted(src, dst):
            if dst == self.state / 'voice_server.py' and not interrupted.failed:
                interrupted.failed = True
                raise OSError('interrupted activation')
            replace(src, dst)

        interrupted.failed = False
        with patch.object(install_local.os, 'replace', interrupted), self.assertRaises(OSError):
            install_local.install(self.state, self.launch, update=True)
        self.assertTrue(interrupted.failed)
        self.assert_previous()
        self.launch.assert_not_called()


if __name__ == '__main__':
    unittest.main()
