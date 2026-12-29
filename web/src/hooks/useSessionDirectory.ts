import { useMemo } from "react";
import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";

export function useSessionDirectory() {
  const client = useQueryClient();
  const query = useInfiniteQuery({
    queryKey: ["session-directory"],
    initialPageParam: "",
    queryFn: ({ pageParam, signal }) => api.listSessionPage(pageParam || undefined, signal),
    getNextPageParam: page => page.has_more && page.next_cursor ? page.next_cursor : undefined,
    retry: false,
  });
  const sessions = useMemo(() => [...new Map((query.data?.pages.flatMap(page => page?.sessions ?? []) ?? []).map(session => [session.id, session])).values()], [query.data]);
  const reset = () => client.resetQueries({ queryKey: ["session-directory"], exact: true });
  return { ...query, sessions, reset };
}
