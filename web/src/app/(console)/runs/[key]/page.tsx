import { RunDetail } from "@/features/runs/run-detail";
export default async function Page({ params }: { params: Promise<{ key: string }> }) {
  const { key } = await params;
  return <RunDetail requestKey={key} />;
}
