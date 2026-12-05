import {Toaster as Sonner} from 'sonner';

/** The toasts' outlet; the app passes the theme it shows. */
function Toaster({theme}: {theme: 'light' | 'dark'}) {
  return (
    <Sonner
      theme={theme}
      position="bottom-right"
      offset={24}
      toastOptions={{
        style: {
          borderRadius: 'var(--radius-control)',
          border: '1px solid var(--border)',
          background: 'var(--popover)',
          color: 'var(--popover-foreground)',
          boxShadow: 'var(--shadow-overlay)',
          fontFamily: 'var(--font-text)',
          padding: '0.875rem 1rem',
        },
      }}
    />
  );
}

export {Toaster};
