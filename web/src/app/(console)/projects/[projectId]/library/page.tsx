import { Binding } from "@/features/library/binding";

export default async function Page({ params }: { params: Promise<{ projectId: string }> }) {
  const { projectId } = await params;
  return <Binding projectId={projectId} />;
}
