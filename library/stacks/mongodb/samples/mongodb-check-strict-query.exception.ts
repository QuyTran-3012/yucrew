import mongoose from 'mongoose';

// `strict` điều khiển lúc ghi, khác với `strictQuery` của filter.
const eventSchema = new mongoose.Schema(
  { name: { type: String, required: true }, at: Date },
  { strict: true, strictQuery: 'throw' },
);

export function connectEvents(databaseUrl: string) {
  mongoose.set('strictQuery', 'throw');
  mongoose.set('autoIndex', false);
  return mongoose.createConnection(databaseUrl).model('Event', eventSchema);
}
