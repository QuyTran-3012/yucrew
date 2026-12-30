import { ApprovalList } from "@/features/approvals/approval-list";
export default async function Page({ searchParams }: { searchParams: Promise<{ gate?: string }> }) {
  const { gate } = await searchParams;
  return <ApprovalList filter={gate ?? null} />;
}
