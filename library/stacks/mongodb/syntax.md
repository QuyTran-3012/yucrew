TypeScript 5.9.3 strict; driver 7.10.1, Mongoose 9.13.7. Đã chạy trên MongoDB 8 thật.

### Callback driver
Từ: driver 5. Nguồn: [1]
```ts good
await users.findOne({ email });
```
```ts old
users.findOne({ email }, (err, doc) => {});
```
Công cụ báo: tsc TS2769; lúc chạy callback không bao giờ được gọi.

### Kết quả update driver
Từ: driver 6. Nguồn: [2]
```ts good
const doc = await users.findOneAndUpdate(filter, update);
```
```ts old
const doc = (await users.findOneAndUpdate(filter, update))?.value;
```
Công cụ báo: tsc TS2339 với schema không có `value`; mặc định trả document hoặc null.

### Bản sau update Mongoose
Từ: Mongoose 9.2. Nguồn: [3]
```ts good
await User.findOneAndUpdate(filter, update, { returnDocument: 'after' });
```
```ts old
await User.findOneAndUpdate(filter, update, { new: true });
```
Công cụ báo: tsc chấp nhận; lúc chạy cảnh báo deprecated.

### Pre hook Mongoose
Từ: Mongoose 9. Nguồn: [3]
```ts good
schema.pre('save', async function () { this.updatedAt = new Date(); });
```
```ts old
schema.pre('save', function (next) { next(); });
```
Công cụ báo: tsc TS2349; lúc chạy `next is not a function`.

### Pipeline update Mongoose
Từ: Mongoose 9. Nguồn: [3]
```ts good
await User.updateOne(filter, [{ $set: { name: 'A' } }], { updatePipeline: true });
```
```ts old
await User.updateOne(filter, [{ $set: { name: 'A' } }]);
```
Công cụ báo: tsc chấp nhận; lúc chạy MongooseError; pipeline không được cast.

### Chuỗi ObjectId
Từ: driver 6. Nguồn: [1]
```ts good
new ObjectId('000000000000000000000001');
```
```ts old
new ObjectId('abcdefghijkl');
```
Công cụ báo: tsc chấp nhận chuỗi; constructor từ chối 12 ký tự đó lúc chạy.

### Tùy chọn client driver
Từ: driver 7. Nguồn: [1]
```ts good
new MongoClient(uri, { maxPoolSize: 8 });
```
```ts old
new MongoClient(uri, { useUnifiedTopology: true });
```
Công cụ báo: tsc TS2353; lúc chạy MongoParseError.

### ObjectId số Mongoose
Từ: Mongoose 9. Nguồn: [3]
```ts good
new mongoose.Types.ObjectId('000000000000000000000001');
```
```ts old
new mongoose.Types.ObjectId(6);
```
Công cụ báo: tsc TS2769; lúc chạy BSONError.

## Nguồn
Ngày truy cập: 2026-12-28.
[1]: https://www.mongodb.com/docs/drivers/node/current/reference/upgrade/
[2]: https://github.com/mongodb/node-mongodb-native/releases/tag/v6.0.0
[3]: https://mongoosejs.com/docs/migrating_to_9.html
