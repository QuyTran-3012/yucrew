import { RequestDetail } from "@/features/requests/request-detail";
export default async function Page({ params }: { params: Promise<{ key: string }> }) {
  const { key } = await params;
  return <RequestDetail requestKey={key} />;
}
