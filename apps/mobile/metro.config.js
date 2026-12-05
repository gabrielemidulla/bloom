const path = require('node:path');

const {getDefaultConfig} = require('expo/metro-config');

const config = getDefaultConfig(__dirname);

// `@bloom/sdk` is linked from the repository, outside this project.
config.watchFolders = [path.resolve(__dirname, '../../packages/sdk-js')];

module.exports = config;
