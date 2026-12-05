import {Toaster as Sonner} from 'sonner';

import {useTheme} from '~/components/theme';

function Toaster() {
  const {resolved} = useTheme();
  return (
    <Sonner
      theme={resolved}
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
