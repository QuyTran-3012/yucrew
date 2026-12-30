// library-expected: no-restricted-syntax
import mongoose from 'mongoose';

const memberSchema = new mongoose.Schema(
  { email: { type: String, required: true }, active: Boolean },
  { strictQuery: true },
);

export const Member = mongoose.model('Member', memberSchema);

export async function removeMember(email: string) {
  const result = await Member.deleteMany({ email });
  return result.deletedCount;
}
