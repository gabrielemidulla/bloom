import {Outlet} from 'react-router';

import {BloomIcon, BloomWordmark} from '~/components/brand';
import {Petals} from '~/components/petals';

export default function AuthLayout() {
  return (
    <div className="relative flex min-h-dvh flex-col items-center overflow-hidden px-(--space-page) py-12">
      <Petals className="absolute top-1/2 left-1/2 size-[max(150vmin,60rem)] -translate-1/2 opacity-[0.09] dark:opacity-[0.12]" />
      <div className="relative flex w-full max-w-[27rem] flex-1 flex-col justify-center gap-10">
        <div className="flex items-center justify-center gap-3">
          <BloomIcon className="size-8" />
          <BloomWordmark className="h-[1.125rem]" />
        </div>
        <main className="content-transition rounded-2xl border bg-background p-7 shadow-sm sm:p-10">
          <Outlet />
        </main>
        <p className="text-center text-[0.8125rem] text-muted-foreground">
          Your models, your data, your hardware.
        </p>
      </div>
    </div>
  );
}
