import { createContext, useContext, useLayoutEffect, useState } from 'react';
import type { ReactNode } from 'react';

const themes = ['light', 'warm', 'dark'] as const;
type Theme = typeof themes[number];
const labels: Record<Theme, string> = {light: '浅色', warm: '暖色', dark: '深色'};
const ThemeContext = createContext<{theme: Theme; setTheme: (theme: Theme) => void} | null>(null);

export function ThemeProvider({children}: {children: ReactNode}) {
  const [theme, setTheme] = useState<Theme>(() => {
    const saved = localStorage.getItem('liancode.theme');
    return themes.find(value => value === saved) ?? (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  });
  useLayoutEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem('liancode.theme', theme);
  }, [theme]);
  return <ThemeContext.Provider value={{theme, setTheme}}>{children}</ThemeContext.Provider>;
}

export function useTheme() {
  const {theme, setTheme} = useContext(ThemeContext)!;
  const next = themes[(themes.indexOf(theme) + 1) % themes.length];
  return {theme, setTheme, nextTheme: next, nextLabel: labels[next]};
}

export function ThemeSettings() {
  const {theme, setTheme} = useTheme();
  return <section className="theme-settings" aria-labelledby="theme-title">
    <h3 id="theme-title">外观主题</h3>
    <div className="theme-options" onKeyDown={event => {
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      event.preventDefault();
      const index = (themes.indexOf(theme) + (event.key === 'ArrowRight' ? 1 : 2)) % themes.length;
      setTheme(themes[index]);
      event.currentTarget.querySelectorAll('button')[index]?.focus();
    }}>
      {themes.map(value => <button key={value} type="button" aria-pressed={theme === value}
        onClick={() => setTheme(value)}>{labels[value]}</button>)}
    </div>
  </section>;
}
