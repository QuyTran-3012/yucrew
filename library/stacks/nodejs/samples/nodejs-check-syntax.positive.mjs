const config = { name: 'worker' };

function loadConfig() {
  return Promise.resolve(config);
}

async function start() {
  const settings = await loadConfig();
  return settings.name;
}

export { start };
