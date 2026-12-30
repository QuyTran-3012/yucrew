import assert from 'node:assert/strict';
import test from 'node:test';

// Thay hàm ví dụ bằng import hàm thực tế của dự án.
// Hợp đồng ví dụ chỉ coi undefined là giá trị thiếu.
function valueOrDefault(value, fallback) {
  return value === undefined ? fallback : value;
}

// Thay tên nhóm và dữ liệu theo hợp đồng cần kiểm.
test('giữ giá trị false', () => {
  const actual = valueOrDefault(false, 'thiếu');
  assert.equal(actual, false);
});

test('giữ giá trị 0', () => {
  const actual = valueOrDefault(0, 'thiếu');
  assert.equal(actual, 0);
});

test('giữ chuỗi rỗng', () => {
  const actual = valueOrDefault('', 'thiếu');
  assert.equal(actual, '');
});

test('dùng mặc định khi thiếu', () => {
  const actual = valueOrDefault(undefined, 'thiếu');
  assert.equal(actual, 'thiếu');
});

test('giữ null khi hợp đồng phân biệt null và thiếu', () => {
  const actual = valueOrDefault(null, 'thiếu');
  assert.equal(actual, null);
});
