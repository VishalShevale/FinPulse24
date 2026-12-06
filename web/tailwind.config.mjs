/** @type {import('tailwindcss').Config} */
export default {
  content: ['./src/**/*.{astro,html,js,jsx,md,mdx,svelte,ts,tsx,vue}'],
  darkMode: 'class',
  theme: {
    extend: {
      fontFamily: {
        serif: ['Newsreader', 'Georgia', 'Cambria', 'Times New Roman', 'serif'],
        sans: ['Inter', 'system-ui', '-apple-system', 'sans-serif'],
        mono: ['JetBrains Mono', 'ui-monospace', 'SFMono-Regular', 'monospace'],
      },
      colors: {
        brand: {
          DEFAULT: '#0F5132',
          light: '#34D399',
        },
        paper: {
          bg: '#FAFAF8',
          surface: '#FFFFFF',
          border: '#E5E7EB',
          ink: '#0F172A',
        },
        charcoal: {
          bg: '#0B0D11',
          surface: '#12151C',
          border: '#222733',
        },
      },
    },
  },
  plugins: [],
};
