/** The commute builder (web spec sections 3 and 5). The line list comes from the server, so the
 * first choice needs no request from the browser; directions and stops load as they are chosen. */
import type { Metadata } from "next";

import { CommuteBuilder } from "@/components/commute/CommuteBuilder";
import { apiBase, apiGet, orNull } from "@/lib/api/client";
import { t } from "@/lib/messages";

// Per request, never at build: the build must not need the API (web spec section 3).
export const dynamic = "force-dynamic";
export const metadata: Metadata = { title: t("builder.title"), robots: { index: false } };

type Props = { searchParams: Promise<{ line?: string }> };

export default async function NewCommutePage({ searchParams }: Props) {
  const { line } = await searchParams;
  const list = await orNull(apiGet("/v1/lines"));
  return (
    <article className="space-y-4">
      <h1 className="text-2xl font-bold">{t("builder.title")}</h1>
      <p>{t("builder.intro")}</p>
      {list === null ? (
        <p role="alert">{t("builder.linesUnavailable")}</p>
      ) : list.lines.length === 0 ? (
        <p>{t("builder.noLines")}</p>
      ) : (
        <CommuteBuilder
          apiUrl={apiBase()}
          // From a line page's "Get alerts for this line"; ignored unless it is a listed line.
          initialLine={list.lines.some((l) => l.line_slug === line) ? line : undefined}
          lines={list.lines.map((l) => ({ line_slug: l.line_slug, display_name: l.display_name }))}
        />
      )}
    </article>
  );
}
