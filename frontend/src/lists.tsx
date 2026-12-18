import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import type { Api, Membership } from "./api";
export function usePages() {
  const [pages, setPages] = useState<string[]>([]);
  return {
    after: pages.at(-1) ?? "",
    links: (next?: string) => (
      <div className="line pagination">
        <button type="button" disabled={!pages.length} onClick={() => setPages(pages.slice(0, -1))}>
          Previous
        </button>
        <small>Page {pages.length + 1}</small>
        <button type="button" disabled={!next} onClick={() => next && setPages([...pages, next])}>
          Next
        </button>
      </div>
    ),
  };
}

export type Props = { api: Api; membership: Membership };
export function useList<T extends { id: string }>(
  { api, membership }: Props,
  path: string,
  cursor = "after",
) {
  const page = usePages();
  const rows = useQuery({
    queryKey: [path, membership.organization.id, page.after],
    queryFn: ({ signal }) =>
      api.get<T[]>(`${path}?limit=11${page.after ? `&${cursor}=${page.after}` : ""}`, signal),
  });
  return {
    rows: rows.isError ? [] : (rows.data?.slice(0, 10) ?? []),
    refresh: rows.refetch,
    footer: (
      <>
        {rows.isError ? (
          <p role="alert">
            Could not load records.{" "}
            <button type="button" onClick={() => rows.refetch()}>
              Retry
            </button>
          </p>
        ) : rows.isPending ? (
          <p className="empty">Loading…</p>
        ) : !rows.data.length ? (
          <p className="empty">No records yet</p>
        ) : null}
        {page.links(rows.data?.[10] ? rows.data[9].id : undefined)}
      </>
    ),
  };
}
