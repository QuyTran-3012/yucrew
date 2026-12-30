import test from 'node:test';
import assert from 'node:assert/strict';
import { NextRequest, NextResponse } from 'next/server.js';

// Thay nguồn dữ liệu bằng kho dữ liệu của ứng dụng.
const articles = new Map([
  ['handbook', { title: 'Hướng dẫn', owner: 'lan' }],
]);

// Handler thật lấy người dùng từ phiên đã xác thực; không tin tên người dùng client gửi lên.
function createGET(source, currentUser) {
  return async function GET(request, { params }) {
    const user = await currentUser(request);
    const { slug } = await params;
    const article = source.get(slug);
    if (!article || !user || article.owner !== user) {
      return NextResponse.json({ error: 'Not found' }, { status: 404 });
    }
    return NextResponse.json({ title: article.title });
  };
}

// Thay bằng hàm đọc phiên của ứng dụng; test chỉ quyết định ai đang đăng nhập.
const call = (slug, user) => createGET(articles, async () => user)(
  new NextRequest('http://localhost/articles/' + slug),
  { params: Promise.resolve({ slug }) },
);

test('trả bài viết được phép', async () => {
  const response = await call('handbook', 'lan');
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { title: 'Hướng dẫn' });
});

test('trả 404 khi bài viết không tồn tại', async () => {
  const response = await call('missing', 'lan');
  assert.equal(response.status, 404);
  assert.deepEqual(await response.json(), { error: 'Not found' });
});

test('không trả dữ liệu khi thiếu quyền', async () => {
  const response = await call('handbook', 'mai');
  assert.equal(response.status, 404);
  assert.deepEqual(await response.json(), { error: 'Not found' });
});

test('không trả dữ liệu khi chưa đăng nhập', async () => {
  const response = await call('handbook', null);
  assert.equal(response.status, 404);
});
