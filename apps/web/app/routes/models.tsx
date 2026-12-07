import {
  CloudIcon,
  GaugeIcon,
  HardDriveIcon,
  LibraryIcon,
  TelescopeIcon,
  WaypointsIcon,
} from 'lucide-react';
import {useSearchParams} from 'react-router';

import {Advanced, Tabs, TabsContent, TabsList, TabsTrigger} from '@bloom/ui';
import {PartOfAdvanced} from '~/components/mode';
import {AssignmentsTab} from '~/components/models/assignments';
import {FindTab} from '~/components/models/find';
import {LibraryTab} from '~/components/models/library';
import {OverviewTab} from '~/components/models/overview';
import {ProvidersTab} from '~/components/models/providers';
import {StorageTab} from '~/components/models/storage';
import {useCrumbs} from '~/components/shell/crumbs';

const TABS = [
  'overview',
  'library',
  'find',
  'assignments',
  'providers',
  'storage',
];

export default function Models() {
  useCrumbs({label: 'Models'});
  const [params, setParams] = useSearchParams();
  // `roles` was this tab's name before; old links still land on it.
  const asked =
    params.get('tab') === 'roles' ? 'assignments' : params.get('tab');
  const tab = TABS.includes(asked ?? '') ? asked! : 'overview';
  return (
    <Tabs
      value={tab}
      onValueChange={next =>
        setParams(next === 'overview' ? {} : {tab: next}, {replace: true})
      }
    >
      <div className="sticky top-0 z-10 mx-auto w-full max-w-5xl bg-background px-(--space-page) pt-4">
        <TabsList>
          <TabsTrigger value="overview">
            <GaugeIcon />
            Overview
          </TabsTrigger>
          <TabsTrigger value="library">
            <LibraryIcon />
            Library
          </TabsTrigger>
          <TabsTrigger value="find">
            <TelescopeIcon />
            Find
          </TabsTrigger>
          <Advanced>
            <TabsTrigger value="assignments">
              <WaypointsIcon />
              Assignments
            </TabsTrigger>
            <TabsTrigger value="providers">
              <CloudIcon />
              Providers
            </TabsTrigger>
          </Advanced>
          <TabsTrigger value="storage">
            <HardDriveIcon />
            Storage
          </TabsTrigger>
        </TabsList>
      </div>
      <div className="mx-auto w-full max-w-5xl px-(--space-page) pb-(--space-section)">
        <TabsContent value="overview">
          <OverviewTab />
        </TabsContent>
        <TabsContent value="library">
          <LibraryTab />
        </TabsContent>
        <TabsContent value="find">
          <FindTab />
        </TabsContent>
        <TabsContent value="assignments">
          {/* Simple lets Bloom assign; a shared link says where this lives. */}
          <Advanced fallback={<PartOfAdvanced />}>
            <AssignmentsTab />
          </Advanced>
        </TabsContent>
        <TabsContent value="providers">
          <Advanced fallback={<PartOfAdvanced />}>
            <ProvidersTab />
          </Advanced>
        </TabsContent>
        <TabsContent value="storage">
          <StorageTab />
        </TabsContent>
      </div>
    </Tabs>
  );
}
