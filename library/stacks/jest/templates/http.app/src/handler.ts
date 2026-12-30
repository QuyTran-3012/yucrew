import type { IncomingMessage, ServerResponse } from 'node:http';

export function handler(req: IncomingMessage, res: ServerResponse): void {
  res.setHeader('content-type', 'application/json');
  if (req.method !== 'GET') {
    res.statusCode = 405;
    res.end(JSON.stringify({ error: 'method not allowed' }));
  } else if (req.url === '/items') {
    res.end(JSON.stringify({ items: ['book'] }));
  } else {
    res.statusCode = 404;
    res.end(JSON.stringify({ error: 'not found' }));
  }
}
