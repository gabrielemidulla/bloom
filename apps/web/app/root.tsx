import {
  MutationCache,
  QueryClient,
  QueryClientProvider,
} from '@tanstack/react-query';
import {useState} from 'react';
import {
  isRouteErrorResponse,
  Link,
  Links,
  Meta,
  Outlet,
  Scripts,
  ScrollRestoration,
} from 'react-router';
import {toast} from 'sonner';

import type {Route} from './+types/root';
import './app.css';
import {BloomIcon} from './components/brand';
import {ConfirmProvider} from './components/confirm';
import {ThemeProvider, themeScript} from './components/theme';
import {Button} from './components/ui/button';
import {Toaster} from './components/ui/sonner';
import {TooltipProvider} from './components/ui/tooltip';

export const meta: Route.MetaFunction = () => [{title: 'Bloom'}];

export function Layout({children}: {children: React.ReactNode}) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <meta charSet="utf-8" />
        <meta name="viewport" content="width=device-width, initial-scale=1" />
        <meta name="color-scheme" content="light dark" />
        <script dangerouslySetInnerHTML={{__html: themeScript}} />
        <Meta />
        <Links />
      </head>
      <body>
        {children}
        <ScrollRestoration />
        <Scripts />
      </body>
    </html>
  );
}

function createQueryClient() {
  return new QueryClient({
    defaultOptions: {queries: {staleTime: 15_000, retry: 1}},
    mutationCache: new MutationCache({
      onError: (error, _input, _context, mutation) => {
        if (!mutation.meta?.inlineError) toast.error(error.message);
      },
    }),
  });
}

export default function App() {
  const [queryClient] = useState(createQueryClient);
  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>
        <TooltipProvider delayDuration={300}>
          <ConfirmProvider>
            <Outlet />
          </ConfirmProvider>
        </TooltipProvider>
        <Toaster />
      </ThemeProvider>
    </QueryClientProvider>
  );
}

export function HydrateFallback() {
  return (
    <div className="flex min-h-dvh items-center justify-center">
      <BloomIcon className="size-8 animate-pulse text-muted-foreground" />
    </div>
  );
}

export function ErrorBoundary({error}: Route.ErrorBoundaryProps) {
  const notFound = isRouteErrorResponse(error) && error.status === 404;
  const detail = notFound
    ? 'Nothing lives at this address. It may have moved, or the module was uninstalled.'
    : error instanceof Error
      ? error.message
      : 'Reload the page. If it keeps happening, check the logs of core.';
  return (
    <main className="flex min-h-dvh flex-col items-center justify-center gap-6 p-(--space-page) text-center">
      <BloomIcon className="size-10" />
      <div className="space-y-2">
        <h1 className="text-2xl font-semibold tracking-tight">
          {notFound ? 'Page not found' : 'Something broke'}
        </h1>
        <p className="max-w-sm text-balance text-muted-foreground">{detail}</p>
      </div>
      <Button asChild variant="secondary">
        <Link to="/">Back to home</Link>
      </Button>
    </main>
  );
}
