import { LibraryStack } from "@/features/library/stack";
export default async function LibraryStackPage({ params }: { params: Promise<{ stack: string }> }) {
  const { stack } = await params;
  return <LibraryStack stack={stack} />;
}
