"use client";
import { useStudio } from "@/lib/studio-provider";
import { StatusBadge } from "./status-badge";

export function SimulatedBadge() {
  return <StatusBadge code="simulated" />;
}

/** Nhãn cạnh nút bấm: chỉ hiện khi bấm vào thật sự không gọi model hay GitHub. */
export function SimulatedAction() {
  const { client, snapshot } = useStudio();
  return client?.simulation || snapshot?.simulated ? <SimulatedBadge /> : null;
}
