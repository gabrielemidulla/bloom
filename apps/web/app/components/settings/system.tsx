import {
  ActivityIcon,
  ArrowUpRightIcon,
  CpuIcon,
  GlobeIcon,
  MemoryStickIcon,
  ServerIcon,
  ShieldIcon,
  TagIcon,
  TriangleAlertIcon,
} from 'lucide-react';
import {Link} from 'react-router';

import {BrandLogo, Skeleton} from '@bloom/ui';
import {SectionLabel} from '@bloom/ui/page';
import {SANDBOX_TIERS} from '~/components/access';
import {QueryView} from '~/components/states';
import {useCan, useHardware, useSystemInfo} from '~/data/queries';
import type {SystemInfo} from '~/data/types';
import {formatMemory} from '~/lib/format';

import {CopyButton} from './parts';

function Row({
  icon: Icon,
  label,
  children,
}: {
  icon: typeof ServerIcon;
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex min-h-14 flex-wrap items-center gap-x-4 gap-y-1 py-3">
      <dt className="flex w-40 items-center gap-2.5 text-muted-foreground">
        <Icon aria-hidden className="size-4 stroke-[1.75]" />
        {label}
      </dt>
      <dd className="flex min-w-0 flex-1 basis-56 items-center justify-between gap-3">
        {children}
      </dd>
    </div>
  );
}

function Hardware() {
  const hardware = useHardware();
  if (hardware.isPending) return <Skeleton className="h-5 w-48" />;
  if (hardware.isError) {
    return <span className="text-muted-foreground">Not available</span>;
  }
  const {gpus, cpu_name, cpu_count, ram_total_mb} = hardware.data;
  const gpu = gpus[0];
  return (
    <>
      <span className="flex min-w-0 items-center gap-2.5">
        {gpu && /nvidia|geforce|rtx|quadro|tesla/i.test(gpu.name) && (
          <BrandLogo name="nvidia" size={20} />
        )}
        <span className="truncate">
          {gpu
            ? `${gpu.name} · ${formatMemory(gpu.total_mb)}`
            : `${cpu_name ?? `${cpu_count} CPU cores`} · ${formatMemory(ram_total_mb)} RAM`}
        </span>
      </span>
      <Link
        to="/models"
        className="flex shrink-0 items-center gap-1 text-[0.8125rem] text-muted-foreground transition-colors hover:text-foreground"
      >
        Models
        <ArrowUpRightIcon className="size-3.5" />
      </Link>
    </>
  );
}

/** How modules are confined here, and what that leaves open. */
function Sandbox({sandbox}: {sandbox: SystemInfo['sandbox']}) {
  const [label, meaning] = SANDBOX_TIERS[sandbox.tier];
  return (
    <div className="min-w-0 space-y-1">
      <p>
        <span className="font-medium">{label}</span>
        {/* Warnings say it better, for the machine at hand. */}
        {sandbox.warnings.length === 0 && (
          <span className="text-muted-foreground"> · {meaning}</span>
        )}
      </p>
      {sandbox.warnings.map(warning => (
        <p
          key={warning}
          className="flex gap-2 text-[0.8125rem] text-muted-foreground"
        >
          <TriangleAlertIcon className="mt-0.5 size-3.5 shrink-0 text-warning" />
          {warning}
        </p>
      ))}
    </div>
  );
}

/** About this Bloom: its name, version, address and machine. */
export function System() {
  const system = useSystemInfo();
  const models = useCan('models:read');
  return (
    <section>
      <SectionLabel icon={<ServerIcon />}>This Bloom</SectionLabel>
      <QueryView
        query={system}
        skeleton={<Skeleton className="h-56 rounded-xl" />}
      >
        {info => {
          const address = info.public_url ?? location.origin;
          return (
            <dl className="divide-y border-y">
              <Row icon={TagIcon} label="Name">
                <span className="truncate font-medium">{info.name}</span>
              </Row>
              <Row icon={ActivityIcon} label="Version">
                <span className="font-mono text-[0.8125rem]">
                  {info.version}
                </span>
              </Row>
              <Row icon={GlobeIcon} label="Address">
                <span className="truncate font-mono text-[0.8125rem]">
                  {address}
                </span>
                <CopyButton value={address} what="Address" label={null} />
              </Row>
              <Row icon={MemoryStickIcon} label="Model manager">
                {info.models_reachable ? (
                  <span>Connected</span>
                ) : (
                  <span className="flex items-center gap-2 text-destructive">
                    <span className="size-1.5 rounded-full bg-destructive" />
                    Not reachable
                  </span>
                )}
              </Row>
              <Row icon={ShieldIcon} label="Sandbox">
                <Sandbox sandbox={info.sandbox} />
              </Row>
              {models && (
                <Row icon={CpuIcon} label="Hardware">
                  <Hardware />
                </Row>
              )}
            </dl>
          );
        }}
      </QueryView>
    </section>
  );
}
