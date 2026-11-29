
import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  // @splunk/react-ui, react-icons and themes ship CommonJS only, flagged
  // __esModule. Vite 8 gives a "type": "module" package Node's interop, where a
  // default import of such a module is the whole exports object, so
  // `import Text from '@splunk/react-ui/Text'` arrives as a module namespace
  // and styled(Text) throws "Cannot create styled-component for component:
  // [object Module]" at load. Keep the pre-8 __esModule-aware interop until
  // those packages ship ESM.
  legacy: { inconsistentCjsInterop: true },
  server: {
    host: '0.0.0.0',
    port: 5173,
    proxy: { '/api': 'http://localhost:3011' },
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/setupTests.ts'],
    globals: true,
    // Vitest owns src/** unit tests. Playwright (tests/e2e) has its own runner.
    exclude: ['node_modules', 'dist', 'dist-server', 'tests/e2e/**'],
    coverage: {
      provider: 'v8',
      reporter: ['text', 'json', 'html'],
      include: ['src/**/*.{ts,tsx}'],
      exclude: [
        'src/setupTests.ts',
        'src/**/*.test.{ts,tsx}',
        'src/vite-env.d.ts',
        'tests/**',
      ],
    },
  },
});
