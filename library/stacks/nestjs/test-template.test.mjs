import 'reflect-metadata';
import { Inject, Injectable, Module, ForbiddenException } from '@nestjs/common';
import { Test } from '@nestjs/testing';
import { test } from 'node:test';
import assert from 'node:assert/strict';

// Thay cổng ngoài và dữ liệu bằng hợp đồng của ứng dụng.
const STORE = Symbol('STORE');
class Store {
  constructor() { this.closed = false; }
  find(id) { return { id, owner: 7 }; }
  close() { this.closed = true; }
}
class Orders {
  constructor(store) { this.store = store; }
  read(id, userId) {
    const order = this.store.find(id);
    if (order.owner !== userId) throw new ForbiddenException();
    return order;
  }
  onModuleDestroy() { this.store.close(); }
}
Inject(STORE)(Orders, undefined, 0);
Injectable()(Orders);
class OrdersModule {}
Module({ providers: [Orders, { provide: STORE, useClass: Store }], exports: [Orders] })(OrdersModule);

// Giữ module và provider thật; chỉ thay cổng kết nối bên ngoài.
test('orders-result-refusal-and-close', async () => {
  const port = new Store();
  const module = await Test.createTestingModule({ imports: [OrdersModule] })
    .overrideProvider(STORE).useValue(port).compile();
  try {
    const orders = module.get(Orders);
    assert.deepEqual(orders.read(12, 7), { id: 12, owner: 7 }, 'kết quả');
    assert.throws(() => orders.read(12, 8), ForbiddenException, 'từ chối');
  } finally {
    await module.close();
  }
  assert.equal(port.closed, true, 'tài nguyên đã đóng');
});
