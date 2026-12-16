import { Component, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { useRouteHeading } from "@/components/RouteFocus";

interface Props {
  children: ReactNode;
}
interface State {
  error: Error | null;
}

function ErrorHeading() {
  const headingRef = useRouteHeading();
  return <h1 ref={headingRef} tabIndex={-1} className="text-xl font-semibold">Something went wrong on this page</h1>;
}

/**
 * Catches render errors in the page tree so one component's bug shows a
 * recoverable message instead of blanking the whole app. Wraps the routed content
 * (below the nav), so navigation still works after a page crash.
 */
export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error) {
    // Surfaced in the console for debugging; the UI stays usable.
    console.error("Page error:", error);
  }

  render() {
    if (this.state.error) {
      return (
        <div className="mx-auto max-w-lg py-16 text-center">
          <ErrorHeading />
          <p className="mt-2 text-sm text-muted-foreground">
            The rest of the app still works — try again, or go back.
          </p>
          <div className="mt-6 flex justify-center gap-2">
            <Button onClick={() => this.setState({ error: null })}>Try again</Button>
            <Button variant="outline" onClick={() => (window.location.href = "/")}>
              Go home
            </Button>
          </div>
        </div>
      );
    }
    return this.props.children;
  }
}
