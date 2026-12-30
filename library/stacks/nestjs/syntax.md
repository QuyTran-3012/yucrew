NestJS common/core/testing 11.1.6; TypeScript 5.9.3; reflect-metadata 0.2.2; rxjs 7.8.2.

### Inject interface
Từ: 11.1.6. Nguồn: [1]
```ts good
import {Inject,Injectable} from '@nestjs/common';
interface Port { n: number }
export const P='P';
@Injectable() export class S { constructor(@Inject(P) public p: Port) {} }
```
```ts old
import {Injectable} from '@nestjs/common';
interface Port { n: number }
@Injectable() export class S { constructor(public p: Port) {} }
```
Công cụ báo: không, vì resolve S báo UnknownDependenciesException.
### Inject đối số factory
Từ: 11.1.6. Nguồn: [1]
```ts good
export const provider={provide:'X',useFactory:(n:number)=>n+1,inject:['N']};
```
```ts old
export const provider={provide:'X',useFactory:(n:number)=>n+1};
```
Công cụ báo: không, vì X là NaN.
### Import class cần inject
Từ: 11.1.6. Nguồn: [1]
```ts good
import {Injectable} from '@nestjs/common';
import {ModuleRef} from '@nestjs/core';
@Injectable() export class S { constructor(public ref: ModuleRef) {} }
```
```ts old
import {Injectable} from '@nestjs/common';
import type {ModuleRef} from '@nestjs/core';
@Injectable() export class S { constructor(public ref: ModuleRef) {} }
```
Công cụ báo: không, vì `import type` xóa token; resolve S báo UnknownDependenciesException.
### Guard toàn cục cần inject
Từ: 11.1.6. Nguồn: [2]
```ts good
import {APP_GUARD} from '@nestjs/core';
export const guard=(G:new(...a:never[])=>object)=>({provide:APP_GUARD,useClass:G});
```
```ts old
import type {CanActivate,INestApplication} from '@nestjs/common';
export const guard=(app:INestApplication,G:new()=>CanActivate)=>app.useGlobalGuards(new G());
```
Công cụ báo: không, vì `new G()` nằm ngoài DI nên dependency là undefined.
### Lấy provider transient hoặc request
Từ: 11.1.6. Nguồn: [3]
```ts good
import type {ModuleRef} from '@nestjs/core';
export const load=<T>(ref:ModuleRef,S:new()=>T)=>ref.resolve(S);
```
```ts old
import type {ModuleRef} from '@nestjs/core';
export const load=<T>(ref:ModuleRef,S:new()=>T)=>ref.get(S);
```
Công cụ báo: không, vì `get` ném InvalidClassScopeException.
### Không dùng schema của Nest 12
Từ: 11.1.6. Nguồn: [4]
```ts good
import {Body} from '@nestjs/common';
export class C { f(@Body() value: unknown) { return value; } }
```
```ts old
import {Body} from '@nestjs/common';
export class C { f(@Body({schema:{}}) value: unknown) { return value; } }
```
Công cụ báo: TS2769.
## Nguồn
[1]: https://docs.nestjs.com/fundamentals/custom-providers
[2]: https://docs.nestjs.com/guards
[3]: https://docs.nestjs.com/fundamentals/module-ref
[4]: https://docs.nestjs.com/migration-guide
