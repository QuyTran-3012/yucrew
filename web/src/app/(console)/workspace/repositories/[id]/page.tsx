import { RepositoryDetail } from "@/features/repositories/repository-detail";
export default async function RepositoryPage({
  params,
  searchParams,
}: {
  params: Promise<{ id: string }>;
  searchParams: Promise<{ project?: string; operation?: string }>;
}) {
  const { id } = await params;
  const { project, operation } = await searchParams;
  return <RepositoryDetail id={id} projectId={project} operationId={operation} />;
}
