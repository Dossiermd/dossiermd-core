import { Component, lazy, type ComponentProps, type ComponentType, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { useRouteHeading } from "@/components/RouteFocus";

interface Props {
  children: ReactNode;
}
interface State {
  error: Error | null;
}

class PageLoadError extends Error {
  constructor(cause: unknown, readonly startAfresh: () => void) { super(String(cause)); }
}

/** A page whose code is fetched on first visit. A failed fetch (offline, or a tab left open across a
 *  release whose files are gone) reaches the ErrorBoundary as a PageLoadError. React keeps a failed
 *  `lazy` for good, so the boundary asks for a fresh one before the page is opened again. */
export function lazyPage<Page extends ComponentType<any>>(load: () => Promise<Page>): ComponentType<ComponentProps<Page>> {
  const attempt = (): ComponentType<any> => lazy(() => load().then((page) => ({ default: page }), (cause: unknown) => {
    throw new PageLoadError(cause, () => { Current = attempt(); });
  }));
  let Current = attempt();
  return function LazyPage(props) { return <Current {...props} />; };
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

  componentWillUnmount() {
    if (this.state.error instanceof PageLoadError) this.state.error.startAfresh();
  }

  private loadRetried = false;

  private tryAgain = () => {
    const { error } = this.state;
    if (error instanceof PageLoadError) {
      // Failing twice while online means a new release replaced the file: only a reload finds the
      // new one. Offline, a reload would swap the running app for the browser's error page.
      if (this.loadRetried && navigator.onLine) { window.location.reload(); return; }
      this.loadRetried = true;
      error.startAfresh();
    }
    this.setState({ error: null });
  };

  render() {
    if (this.state.error) {
      const notLoaded = this.state.error instanceof PageLoadError;
      return (
        <div className="mx-auto max-w-lg py-16 text-center">
          <ErrorHeading>{notLoaded ? "This page couldn't load" : "Something went wrong on this page"}</ErrorHeading>
          <p className="mt-2 text-sm text-muted-foreground">
            {notLoaded ? "Check your connection and try again." : "The rest of the app still works — try again, or go back."}
          </p>
          <div className="mt-6 flex justify-center gap-2">
            <Button onClick={this.tryAgain}>Try again</Button>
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
