// Design system, written by Ymer Factory. Every colour, size, space and radius in the app
// comes from here, so the whole app changes together. Change the palette to fit the
// product (keep text contrast at 4.5:1 or more; Ymer's design check measures it), and
// use these values in StyleSheet.create everywhere else instead of literal colours.
import { useColorScheme } from 'react-native';

export const palettes = {
  light: {
    bg: '#f6f7f9',
    surface: '#ffffff',
    surfaceMuted: '#eef0f3',
    border: '#d9dde3',
    borderStrong: '#b8bec8',
    text: '#15171c',
    textMuted: '#5a606c',
    accent: '#4f46e5',
    accentPressed: '#4338ca',
    accentSoft: '#eef0ff',
    onAccent: '#ffffff',
    success: '#166534',
    successSoft: '#e8f6ee',
    warning: '#8a5300',
    warningSoft: '#fdf3e1',
    danger: '#b42318',
    dangerSoft: '#fdeceb',
  },
  dark: {
    bg: '#0e1015',
    surface: '#161920',
    surfaceMuted: '#1e222b',
    border: '#2b303b',
    borderStrong: '#3c4350',
    text: '#eceef3',
    textMuted: '#a2a9b7',
    accent: '#8c94ff',
    accentPressed: '#a5abff',
    accentSoft: '#23264a',
    onAccent: '#0e1015',
    success: '#4ade80',
    successSoft: '#12291c',
    warning: '#fbbf24',
    warningSoft: '#2c2210',
    danger: '#f87171',
    dangerSoft: '#331617',
  },
};

export type Palette = typeof palettes.light;

// A 4-point grid.
export const space = { xs: 4, sm: 8, md: 12, lg: 16, xl: 24, xxl: 32, xxxl: 48 };

export const radius = { sm: 6, md: 10, lg: 14, full: 999 };

export const type = {
  caption: { fontSize: 12, lineHeight: 16 },
  small: { fontSize: 14, lineHeight: 20 },
  body: { fontSize: 16, lineHeight: 24 },
  bodyStrong: { fontSize: 16, lineHeight: 24, fontWeight: '600' as const },
  title: { fontSize: 20, lineHeight: 26, fontWeight: '600' as const },
  headline: { fontSize: 28, lineHeight: 34, fontWeight: '700' as const },
};

// The smallest touch target (Apple and Android guidelines: 44 and 48 points).
export const touchTarget = 48;

export function useTheme(): { colors: Palette; dark: boolean } {
  const dark = useColorScheme() === 'dark';
  return { colors: dark ? palettes.dark : palettes.light, dark };
}
