import { createServer } from 'node:http';

const server = createServer((req, res) => {
  const url = new URL(req.url, 'http://127.0.0.1');
  if (url.pathname === '/login') {
    if (url.searchParams.get('variant') !== 'no-cookie') {
      res.setHeader('Set-Cookie', 'demo=viewer; Path=/; HttpOnly; SameSite=Strict');
    }
    res.end('Signed in');
    return;
  }
  const authorized = req.headers.cookie?.includes('demo=viewer') && url.searchParams.get('variant') !== 'unauthorized';
  res.statusCode = authorized ? 200 : 401;
  res.end(authorized ? 'Member area' : 'Unauthorized');
});
server.listen(0, '127.0.0.1', () => console.log(server.address().port));
