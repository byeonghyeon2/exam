import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

const root = resolve(__dirname, '../..');

describe('합격비서 installable PWA', () => {
  it('uses the 합격비서 name in the document and web manifest', () => {
    const html = readFileSync(resolve(root, 'index.html'), 'utf8');
    const manifest = JSON.parse(readFileSync(resolve(root, 'public/manifest.webmanifest'), 'utf8'));
    expect(html).toContain('<title>합격비서</title>');
    expect(html).toContain('rel="manifest"');
    expect(html).toContain('rel="icon" href="/icons/hapgyeokbiseo-favicon-64.png"');
    expect(html).toContain('rel="apple-touch-icon" href="/icons/hapgyeokbiseo-192.png"');
    expect(manifest.name).toBe('합격비서');
    expect(manifest.short_name).toBe('합격비서');
    expect(manifest.display).toBe('standalone');
    expect(manifest.icons).toEqual(expect.arrayContaining([
      expect.objectContaining({ src: '/icons/hapgyeokbiseo-192.png', sizes: '192x192' }),
      expect.objectContaining({ src: '/icons/hapgyeokbiseo-512.png', sizes: '512x512' }),
    ]));
  });

  it('registers a service worker and never caches API or authentication requests', () => {
    const main = readFileSync(resolve(root, 'src/main.tsx'), 'utf8');
    const worker = readFileSync(resolve(root, 'public/service-worker.js'), 'utf8');
    expect(main).toContain("serviceWorker.register('/service-worker.js')");
    expect(worker).toContain("url.pathname.startsWith('/api/')");
    expect(worker).toContain("request.mode === 'navigate'");
    expect(worker).not.toContain("addEventListener('push'");
    expect(worker).not.toContain("addEventListener('notificationclick'");
  });

  it('ships correctly sized icons generated from the supplied artwork', () => {
    for (const [name, size] of [['hapgyeokbiseo-favicon-64.png', 64], ['hapgyeokbiseo-192.png', 192], ['hapgyeokbiseo-main-192.png', 192], ['hapgyeokbiseo-512.png', 512]] as const) {
      const png = readFileSync(resolve(root, `public/icons/${name}`));
      expect(png.readUInt32BE(16)).toBe(size);
      expect(png.readUInt32BE(20)).toBe(size);
    }
  });

  it('self-hosts application fonts so the production CSP cannot change typography', () => {
    const main = readFileSync(resolve(root, 'src/main.tsx'), 'utf8');
    const styles = readFileSync(resolve(root, 'src/styles.css'), 'utf8');
    const packageJson = JSON.parse(readFileSync(resolve(root, 'package.json'), 'utf8'));

    expect(styles).not.toMatch(/https?:\/\/fonts\.(googleapis|gstatic)\.com/);
    expect(main).toContain("import '@fontsource-variable/dm-sans';");
    expect(main).toContain("import '@fontsource-variable/noto-sans-kr';");
    expect(packageJson.dependencies).toHaveProperty('@fontsource-variable/dm-sans');
    expect(packageJson.dependencies).toHaveProperty('@fontsource-variable/noto-sans-kr');
  });
});
