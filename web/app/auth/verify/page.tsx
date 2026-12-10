/** Where an emailed sign-in link lands (API spec section 5.1; ADR-010). */
import type { Metadata } from "next";

import { VerifyLink } from "@/components/account/VerifyLink";
import { apiBase } from "@/lib/api/client";
import { t } from "@/lib/messages";

export const dynamic = "force-dynamic";
// No referrer from this page: the token is in the fragment, which is never sent, but nothing
// about a sign-in should travel to another site either.
export const metadata: Metadata = {
  title: t("verify.title"),
  robots: { index: false },
  referrer: "no-referrer",
};

export default function VerifyPage() {
  return (
    <article className="space-y-4">
      <h1 className="text-2xl font-bold">{t("verify.title")}</h1>
      <VerifyLink apiUrl={apiBase()} />
    </article>
  );
}
