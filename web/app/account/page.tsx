/** Sign in, see which email is signed in, sign out, delete the account (web spec section 3). */
import type { Metadata } from "next";

import { Account } from "@/components/account/Account";
import { apiBase } from "@/lib/api/client";
import { t } from "@/lib/messages";

// Per request, never at build (the build must not need the API's address to be reachable), and
// not for search engines: the page is the same shell for everyone.
export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: t("account.title"), robots: { index: false } };

export default function AccountPage() {
  return (
    <article className="space-y-4">
      <h1 className="text-2xl font-bold">{t("account.title")}</h1>
      <Account apiUrl={apiBase()} />
    </article>
  );
}
