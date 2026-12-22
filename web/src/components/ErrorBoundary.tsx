import { Component, lazy, type ComponentType, type LazyExoticComponent, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { useRouteHeading } from "@/components/RouteFocus";

interface Props {
  children: ReactNode;
}
interface State {
  error: Error | null;
}

class PageLoadError extends Error {}

/** A page whose code is fetched on first visit. A failed fetch (offline, or a tab left open across a
 *  release whose files are gone) reaches the ErrorBoundary as a PageLoadError. */
export function lazyPage<Page extends ComponentType<any>>(load: () => Promise<Page>): LazyExoticComponent<Page> {
  return lazy(() => load().then((page) => ({ default: page }), (cause: unknown) => {
    throw new PageLoadError(String(cause));
  }));
}

function ErrorHeading({ children }: { children: ReactNode }) {
  const headingRef = useRouteHeading();
  return <h1 ref={headingRef} tabIndex={-1} className="text-xl font-semibold">{children}</h1>;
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
      // React keeps a failed page load for good, and only a reload names a new release's files.
      const notLoaded = this.state.error instanceof PageLoadError;
      return (
        <div className="mx-auto max-w-lg py-16 text-center">
          <ErrorHeading>{notLoaded ? "This page couldn't load" : "Something went wrong on this page"}</ErrorHeading>
          <p className="mt-2 text-sm text-muted-foreground">
            {notLoaded ? "Check your connection and try again." : "The rest of the app still works — try again, or go back."}
          </p>
          <div className="mt-6 flex justify-center gap-2">
            <Button onClick={() => (notLoaded ? window.location.reload() : this.setState({ error: null }))}>Try again</Button>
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
