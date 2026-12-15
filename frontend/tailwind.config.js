/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,jsx,ts,tsx}'],
  theme: {
    extend: {
      colors: {
        obsidian: '#050505',
        glass: '#0D0D0D',
        crimson: '#FF1E56',
        cyanHud: '#00F0FF',
        emeraldHud: '#10B981',
        amberHud: '#F59E0B',
      },
    },
  },
  plugins: [],
}
