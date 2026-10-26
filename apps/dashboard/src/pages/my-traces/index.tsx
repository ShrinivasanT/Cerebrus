/** The user's own traces: the admin trace pages bound to /me/traces. */
import TracesPage from "../traces";
import TraceDetailPage from "../traces/TraceDetail";

export default function MyTracesPage() {
  return <TracesPage mine />;
}

export function MyTraceDetailPage() {
  return <TraceDetailPage mine />;
}
