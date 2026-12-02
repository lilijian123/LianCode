import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const styles = readFileSync(new URL('../src/styles.css', import.meta.url), 'utf8');

test('light, warm and dark use the specified background, text, accent and border colors', () => {
  const palettes = {
    light: ['#ffffff', '#1a1a1a', '#2563eb', '#e5e5e5'],
    warm: ['#faf9f5', '#1a1a1a', '#da7756', '#e8e6dc'],
    dark: ['#1a1a1a', '#e5e5e5', '#da7756', '#333333'],
  };
  for (const [theme, colors] of Object.entries(palettes)) {
    const block = styles.match(new RegExp(`:root\\[data-theme="${theme}"\\]\\s*\\{([^}]+)\\}`))?.[1];
    assert.ok(block, `Missing palette: ${theme}`);
    ['bg', 'text', 'accent', 'line'].forEach((token, index) => {
      assert.match(block, new RegExp(`--${token}: ?${colors[index]};`));
    });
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
