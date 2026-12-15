// Rebuild the lock icon from its SVG. The background is a solid color.
const path = require('path'), sharp = require('sharp');
const dest = path.resolve(__dirname, '../../../firmware/components/app_hello/ui');
(async () => {
  for (const name of ['lock']) {
    const svg = path.join(__dirname, name + '.svg');
    const output = sharp(svg);
    await output.png({compressionLevel:9}).toFile(path.join(dest, name + '.png'));
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
