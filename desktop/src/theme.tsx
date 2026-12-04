import { createContext, useContext, useLayoutEffect, useState } from 'react';
import type { ReactNode } from 'react';

const themes = ['light', 'warm', 'dark'] as const;
type Theme = typeof themes[number];
const labels: Record<Theme, string> = {light: '浅色', warm: '暖色', dark: '深色'};
const ThemeContext = createContext<{theme: Theme; setTheme: (theme: Theme) => void} | null>(null);

export function ThemeProvider({children}: {children: ReactNode}) {
  const [theme, setTheme] = useState<Theme>(() => themes.find(value => value === document.documentElement.dataset.theme) ?? 'light');
  useLayoutEffect(() => {
    document.documentElement.dataset.theme = theme;
    try {
      localStorage.setItem('liancode.theme', theme);
    } catch {
      // The selected theme still applies to this window.
    }
  }, [theme]);
  return <ThemeContext.Provider value={{theme, setTheme}}>{children}</ThemeContext.Provider>;
}

export function useTheme() {
  const {theme, setTheme} = useContext(ThemeContext)!;
  const next = themes[(themes.indexOf(theme) + 1) % themes.length];
  return {theme, setTheme, nextTheme: next, nextLabel: labels[next]};
}

export function ThemeSettings({onSaved}: {onSaved: () => void}) {
  const {theme, setTheme} = useTheme();
  return <div role="group" aria-label="主题" className="theme-options" onKeyDown={event => {
      if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
      event.preventDefault();
      const index = (themes.indexOf(theme) + (event.key === 'ArrowRight' ? 1 : 2)) % themes.length;
      setTheme(themes[index]);
      onSaved();
      event.currentTarget.querySelectorAll('button')[index]?.focus();
    }}>
      {themes.map(value => <button key={value} type="button" aria-pressed={theme === value}
        onClick={() => {setTheme(value); onSaved();}}>{labels[value]}</button>)}
  </div>;
}
