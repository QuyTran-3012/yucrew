// library-expected: response-envelope
import 'reflect-metadata';
import { Test } from '@nestjs/testing';
import { RequestMethod } from '@nestjs/common';
import { ApplicationConfig } from '@nestjs/core/application-config.js';
import { RouterExecutionContext } from '@nestjs/core/router/router-execution-context.js';
import { RouteParamsFactory } from '@nestjs/core/router/route-params-factory.js';
import { PipesContextCreator, PipesConsumer } from '@nestjs/core/pipes/index.js';
import { GuardsContextCreator, GuardsConsumer } from '@nestjs/core/guards/index.js';
import { InterceptorsContextCreator, InterceptorsConsumer } from '@nestjs/core/interceptors/index.js';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { DownloadModule, DownloadController } from '../app.ts';
test('response-envelope', async () => {
  const module = await Test.createTestingModule({ imports: [DownloadModule] }).compile();
  try {
    const controller = module.get(DownloadController);
    const container = module.container;
    const key = [...container.getModules()].find(([, value]) => value.metatype === DownloadModule)[0];
    const config = new ApplicationConfig();
    const adapter = { status: (res, code) => { res.status = code; }, reply: (res, body) => res.json(body) };
    const router = new RouterExecutionContext(new RouteParamsFactory(),
      new PipesContextCreator(container, config), new PipesConsumer(),
      new GuardsContextCreator(container, config), new GuardsConsumer(),
      new InterceptorsContextCreator(container, config), new InterceptorsConsumer(), adapter);
    const response = { headers: {}, setHeader(name, value) { this.headers[name] = value; }, json(body) { this.body = body; } };
    await router.create(controller, controller.read, 'read', key, RequestMethod.GET)({}, response, () => {});
    assert.deepEqual(response.body, { data: { id: 7 } }, 'response-envelope');
    assert.equal(response.headers['content-disposition'], 'attachment; filename="item.json"');
    assert.equal(response.status, 200);
  } finally { await module.close(); }
});
