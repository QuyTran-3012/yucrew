// library-expected: cases/04.test.mjs::work-of-a-stopped-worker-is-sent
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createClient } from 'redis';
import { sendInvoices } from '../src/mailer.mjs';

async function withClients(count, run) {
  const clients = Array.from({ length: count }, () =>
    createClient({ url: process.env.DATABASE_URL, socket: { reconnectStrategy: false } }).on(
      'error',
      () => {},
    ),
  );
  try {
    await Promise.all(clients.map((client) => client.connect()));
    await run(...clients);
  } finally {
    for (const client of clients) if (client.isOpen) await client.close();
  }
}

async function stoppedWorker(client) {
  await client.del('invoices');
  await client.xGroupCreate('invoices', 'mailers', '0', { MKSTREAM: true });
  await client.xAdd('invoices', '*', { invoice: 'INV-1' });
  const stop = async () => {
    throw new Error('worker stopped');
  };
  const job = sendInvoices(client, 'first', { send: stop, abandonedAfterMs: 60_000 });
  await assert.rejects(job, /worker stopped/);
}

test('cases/04.test.mjs::work-of-a-stopped-worker-is-sent', async () => {
  await withClients(2, async (first, second) => {
    await stoppedWorker(first);
    await second.xAdd('invoices', '*', { invoice: 'INV-2' });
    const sent = [];
    const send = async (invoice) => {
      sent.push(invoice);
    };
    await sendInvoices(second, 'second', { send, abandonedAfterMs: 0 });
    assert.deepEqual(sent, ['INV-1', 'INV-2']);
    assert.equal((await second.xPending('invoices', 'mailers')).pending, 0);
  });
});

test('work that another worker holds is left alone', async () => {
  await withClients(2, async (first, second) => {
    await stoppedWorker(first);
    const send = async (invoice) => assert.fail(`sent ${invoice}`);
    await sendInvoices(second, 'second', { send, abandonedAfterMs: 60_000 });
    assert.equal((await second.xPending('invoices', 'mailers')).pending, 1);
  });
});
