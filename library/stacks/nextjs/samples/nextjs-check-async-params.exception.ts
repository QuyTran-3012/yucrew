import { NextRequest, NextResponse } from "next/server.js";

const articles: Record<string, string> = {
  handbook: "Hướng dẫn",
};

export async function GET(request: NextRequest) {
  const slug = request.nextUrl.searchParams.get("slug");
  const article = slug === null ? undefined : articles[slug];
  if (article === undefined) {
    return NextResponse.json({ error: "Not found" }, { status: 404 });
  }
  return NextResponse.json({ article });
}
