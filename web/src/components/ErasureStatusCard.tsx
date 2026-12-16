import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { Card, CardContent } from "@/components/ui/card";
import { LoadError } from "@/components/ui/feedback";
import { api } from "@/lib/api";
import { ERASURE_COPY, ERASURE_POLL_MS, erasureDone } from "@/lib/erasure";

export function ErasureStatusCard({
  requestId,
  onCompleted,
}: {
  requestId: string;
  onCompleted?: () => void;
}) {
  const request = useQuery({
    queryKey: ["erasure-request", requestId],
    queryFn: () => api.getErasureRequest(requestId),
    refetchInterval: (q) =>
      q.state.data && erasureDone(q.state.data.status) ? false : ERASURE_POLL_MS,
  });
  const completed = !!request.data && erasureDone(request.data.status);

  useEffect(() => {
    if (completed) onCompleted?.();
  }, [completed, onCompleted]);

  return (
    <Card>
      <CardContent className="pt-5">
        {request.isError ? (
          <LoadError
            variant="inline"
            title="Couldn't check deletion status."
            onRetry={() => void request.refetch()}
            retrying={request.isFetching}
          />
        ) : (
          <p role="status" aria-live="polite" className="text-sm font-medium">
            {completed ? ERASURE_COPY.deleted : ERASURE_COPY.deleting}
          </p>
        )}
      </CardContent>
    </Card>
  );
}
