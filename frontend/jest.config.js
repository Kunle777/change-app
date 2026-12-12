/** Minimal runner for pure-logic unit tests (no React Native preset:
 *  suites here must only import modules without native dependencies). */
module.exports = {
  testEnvironment: 'node',
  roots: ['<rootDir>/utils', '<rootDir>/services/voice'],
  testMatch: ['**/*.test.ts'],
  transform: {
    '^.+\\.tsx?$': [
      'ts-jest',
      { tsconfig: { types: ['jest', 'node'] } },
    ],
  },
};
