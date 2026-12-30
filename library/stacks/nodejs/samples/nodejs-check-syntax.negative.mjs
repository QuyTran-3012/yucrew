// library-expected: node-syntax
const config = { name: 'worker' };

function loadConfig() {
  return Promise.resolve(config);
}

function start() {
  const settings = await loadConfig();
  return settings.name;
}

export { start };
