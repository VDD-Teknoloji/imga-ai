import type { Metadata } from "next";

import { RequireRole } from "@/components/auth/require-role";

import { DigitalAudits } from "./digital-audits";

export const metadata: Metadata = { title: "Dijital Denetim" };

export default function DigitalAuditsPage() {
  return (
    <RequireRole level="super">
      <DigitalAudits />
    </RequireRole>
  );
}
