// Rebuild screen-size derivatives of the two transparent masters with Node + sharp 0.34.
const fs = require('node:fs');
const path = require('node:path');
const sharp = require('sharp');
const root = path.resolve(__dirname, '..');
const web = path.join(root, 'evolvmem/web_static');
const assets = path.join(web, 'v2/assets');
const icon = (name) => path.join(assets, name);
const pngUri = buffer => 'data:image/png;base64,' + buffer.toString('base64');
const sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256];

function packICO(frames) {
  const head = Buffer.alloc(6 + 16 * frames.length);
  head.writeUInt16LE(1, 2);
  head.writeUInt16LE(frames.length, 4);
  let offset = head.length;
  frames.forEach((frame, i) => {
    const p = 6 + i * 16;
    head[p] = head[p+1] = sizes[i] % 256;
    head.writeUInt16LE(1, p+4);
    head.writeUInt16LE(32, p+6);
    head.writeUInt32LE(frame.length, p+8);
    head.writeUInt32LE(offset, p+12);
    offset += frame.length;
  });
  return Buffer.concat([head, ...frames]);
}

function inlineBrand(file, tags) {
  const original = fs.readFileSync(path.join(web, file), 'utf8');
  let html = original;
  for (const [name, url] of Object.entries(tags)) {
    const tag = 'data-brand="' + name + '"';
    const re = new RegExp('(' + tag + ' (?:src|href)=")[^"]*"', 'g');
    if (!re.test(html)) throw new Error('Missing '+tag+' in '+file);
    html = html.replace(re, (_, start) => start + url + '"');
  }
  if (html !== original) fs.writeFileSync(path.join(web, file), html);
}

async function build() {
  const light = await sharp(icon('evolvmem-galaxy-light.svg')).png().toBuffer();
  const dark = await sharp(icon('evolvmem-galaxy.svg')).png().toBuffer();
  const resize = (src, width) => sharp(src).resize(width, width).ensureAlpha();
  const img = {}, fav = {};
  for (const [name, src] of Object.entries({light, dark})) {
    img[name] = await resize(src, 160).webp({ quality: 94, alphaQuality: 100, effort: 6 }).toBuffer();
    fs.writeFileSync(icon('galaxy-'+name+'.webp'), img[name]);
    fav[name] = await resize(src, 48).png({ palette: true, colours: 200 }).toBuffer();
    fs.writeFileSync(icon('favicon-'+name+'.png'), fav[name]);
  }
  const compact = (w, l, d) => [
    '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="'+w+'" height="'+w+'" viewBox="0 0 512 512">',
    '<title>EvolvMem</title>',
    '<style>.night{display:none}@media(prefers-color-scheme:dark){.night{display:inline}.day{display:none}}</style>',
    '<image class="day" width="512" height="512" xlink:href="'+pngUri(l)+'"/>',
    '<image class="night" width="512" height="512" xlink:href="'+pngUri(d)+'"/>',
    '</svg>', ''
  ].join('\n');
  const embed = src => resize(src, 160).png({palette:true, colours:256}).toBuffer();
  const logo = compact(160, await embed(light), await embed(dark));
  fs.writeFileSync(icon('evolvmem-logo.svg'), logo);
  const frames = await Promise.all(sizes.map(size=>resize(light,size).png().toBuffer()));
  const ico = packICO(frames);
  fs.writeFileSync(icon('favicon.ico'), ico);

  // Sign-in must never have to follow an authenticated asset URL.
  for (const name of ['company-login.html','company-login-error.html','login.html']) {
    const tags = { 'tab-light': pngUri(fav.light), 'tab-dark': pngUri(fav.dark),
      light:'data:image/webp;base64,' + img.light.toString('base64') };
    if (name === 'login.html') tags.dark = 'data:image/webp;base64,' + img.dark.toString('base64');
    inlineBrand(name, tags);
  }

  const dir = path.join(root,'client/go/internal/brand/assets');
  fs.writeFileSync(path.join(dir,'logo.svg'),logo);
  fs.writeFileSync(path.join(dir,'evolvmem.ico'),ico);
  for (const size of [16,20,24,32,48,64])
    fs.writeFileSync(path.join(dir,'logo_'+size+'.png'),frames[sizes.indexOf(size)]);
  const sky = path.join(root,'client/go/cmd/evolvmem-tray/sky');
  if (fs.existsSync(sky)) {
    await resize(dark,160).png().toFile(path.join(sky,'orbit.png'));
    await resize(light,160).png().toFile(path.join(sky,'orbit-light.png'));
  }
}
build().catch(e=>{console.error(e); process.exitCode=1;});
