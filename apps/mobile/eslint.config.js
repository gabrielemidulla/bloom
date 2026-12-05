const gts = require('gts');

module.exports = [
  // Expo writes expo-env.d.ts when it starts; it is not ours to format.
  {
    ignores: [
      '.expo/',
      'expo-env.d.ts',
      'src/api/generated/',
      '*.config.js',
    ],
  },
  ...gts,
];
