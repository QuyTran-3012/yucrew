import { NextRequest, NextResponse } from "next/server.js";

type Context = { params: Promise<{ slug: string }> };
const articles: Record<string, string> = {
  handbook: "Hướng dẫn",
};

export async function GET(request: NextRequest, { params }: Context) {
  const slug = (await params).slug;
  const article = articles[slug];
  if (article === undefined) {
    return NextResponse.json({ error: "Not found" }, { status: 404 });
  }
  return NextResponse.json({ article });
}
