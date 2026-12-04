import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import test from 'node:test';

const styles = readFileSync(new URL('../src/styles.css', import.meta.url), 'utf8');

test('all themes supply the same semantic palette and keep a warm non-white popover', () => {
  const palettes = {
    light: ['255 255 255', '26 26 26', '37 99 235', '229 229 229'],
    warm: ['250 249 245', '26 26 26', '218 119 86', '232 230 220'],
    dark: ['26 26 26', '229 229 229', '218 119 86', '51 51 51'],
  };
  for (const [theme, colors] of Object.entries(palettes)) {
    const block = styles.match(new RegExp(`:root\\[data-theme="${theme}"\\]\\s*\\{([^}]+)\\}`))?.[1];
    assert.ok(block, `Missing palette: ${theme}`);
    ['bg-canvas', 'text', 'accent', 'border-subtle'].forEach((token, index) => {
      assert.ok(block.includes(`--${token}: rgb(${colors[index]});`));
    });
    for (const token of ['bg-sidebar', 'bg-surface', 'bg-popover', 'bg-hover', 'bg-active', 'border-focus', 'shadow-popover']) {
      assert.match(block, new RegExp(`--${token}:`));
    }
  }
  const warm = styles.match(/:root\[data-theme="warm"\]\s*\{([^}]+)\}/)?.[1];
  const [, red, green, blue] = warm.match(/--bg-popover: rgb\((\d+) (\d+) (\d+)\)/).map(Number);
  assert.ok(red > green && green > blue && blue < 250);
});

test('desktop uses custom selects and raw color values are confined to theme tokens', () => {
  const source = new URL('../src/', import.meta.url);
  for (const file of readdirSync(source)) {
    const body = readFileSync(new URL(file, source), 'utf8');
    assert.doesNotMatch(body, /<\/?(?:select|option)\b|#[\da-f]{3,8}\b|\bbg-(?:white|black)\b/i, file);
    const componentStyles = file === 'styles.css' ? body.replace(/:root\[data-theme="(?:light|warm|dark)"\]\s*\{[^}]+\}/g, '') : body;
    assert.doesNotMatch(componentStyles, /\b(?:rgba?|hsla?|oklch)\(/i, file);
  }
});

test('sidebar reserves 240 px expanded and a 48 px rail when collapsed', () => {
  assert.match(styles, /\.app\s*\{[^}]*--sidebar-width: 240px;/);
  assert.match(styles, /\.app\.sidebar-hidden\s*\{[^}]*--sidebar-width: 48px;/);
  for (const match of styles.matchAll(/grid-template-columns:\s*([^;]+);/g)) {
    if (match[1].includes('minmax(0, 1fr)') && match[0].includes('sidebar-width')) {
      assert.match(match[1], /^var\(--sidebar-width\) minmax\(0, 1fr\)/);
    }
  }
});
