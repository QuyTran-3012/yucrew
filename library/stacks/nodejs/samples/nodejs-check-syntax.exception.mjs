const config = { name: 'worker' };

function loadConfig() {
  return Promise.resolve(config);
}

function start() {
  return loadConfig().then((settings) => settings.name);
}

export { start };
