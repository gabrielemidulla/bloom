import {Outlet} from 'react-router';

import {Art} from '@bloom/ui';
import {BloomIcon, BloomWordmark} from '~/components/brand';

export default function AuthLayout() {
  return (
    <div className="flex min-h-dvh bg-background lg:p-3">
      <div className="relative flex min-w-0 flex-1 flex-col lg:w-[30rem] lg:flex-none">
        {/* On a phone the art is a header behind the logo. */}
        <Art
          scene="welcome"
          className="absolute inset-x-0 top-0 h-44 [mask-image:linear-gradient(#000_45%,transparent)] lg:hidden"
        />
        <div className="relative flex items-center gap-2.5 px-(--space-page) pt-8 max-lg:text-on-art lg:px-12 lg:pt-9">
          <BloomIcon className="size-7" />
          <BloomWordmark className="h-4" />
        </div>
        <main className="content-transition flex flex-1 flex-col justify-center px-(--space-page) py-12 max-lg:pt-24 lg:px-12">
          <div className="mx-auto w-full max-w-sm lg:mx-0">
            <Outlet />
          </div>
        </main>
        <p className="px-(--space-page) pb-8 text-[0.8125rem] text-muted-foreground lg:px-12">
          Your models, your data, your hardware.
        </p>
      </div>
      <Art
        scene="welcome"
        className="sticky top-3 hidden h-[calc(100dvh-1.5rem)] flex-1 rounded-2xl lg:flex lg:items-end lg:justify-end lg:p-8"
      >
        <BloomIcon className="size-10 text-on-art opacity-25" />
      </Art>
    </div>
  );
}
