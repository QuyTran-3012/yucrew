"use client";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";

export type PageTab = {
  id: string;
  label: string;
  content: ReactNode;
  /** Việc cần xem trong tab: hiện số, và đọc được cho trình đọc màn hình. */
  attention?: { count: number; label: string };
  /** `id` của các phần nằm trong tab, để link `#id` mở đúng tab. */
  anchors?: readonly string[];
};

/**
 * Chia một trang dài thành tab. Tab đang mở nằm ở `?tab=` nên gửi link, tải lại và nút Back đều đúng.
 * Tab chưa mở vẫn được dựng (chỉ ẩn), nên chữ đang gõ không mất khi đổi tab.
 */
export function PageTabs({
  label,
  tabs,
  request,
  className,
}: {
  label: string;
  tabs: readonly PageTab[];
  /** Mở một tab từ nút ở nơi khác trong trang. Mỗi lần bấm một `serial` mới. */
  request?: { tab: string; serial: number };
  className?: string;
}) {
  const [value, setValue] = useState(tabs[0].id);
  const [anchor, setAnchor] = useState<{ id: string } | null>(null);
  const [seen, setSeen] = useState(request?.serial);
  // Đổi ngay lúc dựng, để effect lấy focus của bên gọi chạy khi tab đã hiện.
  if (request && request.serial !== seen) {
    setSeen(request.serial);
    setValue(request.tab);
  }
  const known = tabs.map((tab) => tab.id).join(" ");
  const anchors = tabs.flatMap((tab) => (tab.anchors ?? []).map((id) => `${id}=${tab.id}`)).join(" ");

  const openAnchor = useCallback(
    (id: string) => {
      const owner = anchors
        .split(" ")
        .find((pair) => pair.startsWith(`${id}=`))
        ?.slice(id.length + 1);
      if (!id || !owner) return false;
      setValue(owner);
      setAnchor({ id });
      return true;
    },
    [anchors],
  );

  useEffect(() => {
    const read = () => {
      const wanted = new URLSearchParams(window.location.search).get("tab");
      const ids = known.split(" ");
      if (openAnchor(window.location.hash.slice(1))) return;
      setValue(wanted && ids.includes(wanted) ? wanted : ids[0]);
    };
    read();
    // Bấm lại đúng link đang ở trên URL thì không có `hashchange`, nên nghe cả cú bấm.
    const click = (event: MouseEvent) => {
      const link = event.target instanceof Element ? event.target.closest('a[href^="#"]') : null;
      if (link) openAnchor(link.getAttribute("href")!.slice(1));
    };
    window.addEventListener("popstate", read);
    window.addEventListener("hashchange", read);
    document.addEventListener("click", click);
    return () => {
      window.removeEventListener("popstate", read);
      window.removeEventListener("hashchange", read);
      document.removeEventListener("click", click);
    };
  }, [known, openAnchor]);

  useEffect(() => {
    if (!anchor) return;
    const target = document.getElementById(anchor.id);
    target?.focus({ preventScroll: true });
    target?.scrollIntoView?.({ block: "start" });
  }, [anchor]);

  function choose(next: string) {
    const url = new URL(window.location.href);
    if (next === tabs[0].id) url.searchParams.delete("tab");
    else url.searchParams.set("tab", next);
    url.hash = "";
    window.history.pushState(null, "", `${url.pathname}${url.search}`);
    setValue(next);
  }

  return (
    <Tabs value={value} onValueChange={choose} activationMode="manual" className={cn("min-w-0", className)}>
      <TabsList aria-label={label} className="flex flex-wrap gap-1 border-b border-border pb-2">
        {tabs.map((tab) => (
          <TabsTrigger key={tab.id} value={tab.id}>
            {tab.label}{" "}
            {!!tab.attention?.count && (
              <span
                aria-label={`${tab.attention.count} ${tab.attention.label}`}
                className="ml-2 rounded-full bg-warning-surface px-2 py-0.5 text-xs text-warning"
              >
                {tab.attention.count}
              </span>
            )}
          </TabsTrigger>
        ))}
      </TabsList>
      {tabs.map((tab) => (
        <TabsContent
          key={tab.id}
          value={tab.id}
          forceMount
          className="mt-5 min-w-0 space-y-5 data-[state=inactive]:hidden"
        >
          {tab.content}
        </TabsContent>
      ))}
    </Tabs>
  );
}
