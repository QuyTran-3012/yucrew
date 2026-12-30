"use client";
import { useEffect } from "react";
import { useStudio } from "./studio-provider";

/**
 * A link may name its project: apply it once the projects are known, then drop it from the URL
 * so that the project picker works again.
 */
export function useProjectLink() {
  const { projects, setProject } = useStudio();
  useEffect(() => {
    if (!projects.length) return;
    const apply = () => {
      const url = new URL(window.location.href);
      const target = url.searchParams.get("project");
      if (!target) return;
      url.searchParams.delete("project");
      window.history.replaceState(null, "", url);
      setProject(target);
    };
    apply();
    window.addEventListener("popstate", apply);
    return () => window.removeEventListener("popstate", apply);
  }, [projects, setProject]);
}
