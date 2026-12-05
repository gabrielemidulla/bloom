const path = require('node:path');

const {getDefaultConfig} = require('expo/metro-config');

const config = getDefaultConfig(__dirname);

// `@bloom/ui` is linked from the repository, outside this project.
config.watchFolders = [path.resolve(__dirname, '../../packages/ui')];

module.exports = config;
