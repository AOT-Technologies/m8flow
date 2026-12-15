// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { useTranslation } from 'react-i18next';

import { useActiveTenant, useCapabilities } from '@/components/session/hooks';
import { cn } from '@/lib/utils';
import { HomeStatsGrid } from './components/HomeStatsGrid';
import { MyTasksList } from './components/MyTasksList';
import { RecentInstancesTable } from './components/RecentInstancesTable';

export default function HomePage() {
  const { t } = useTranslation();
  const { scopedTenantId, isSuperAdmin } = useActiveTenant();
  const { canReadHomeTaskCount, canReadProcessInstances, canReadTaskReview } = useCapabilities();

  return (
    <main className="flex-1 px-11 py-10">
      <div className="mb-7">
        <h1 className="font-display text-[32px] font-semibold tracking-tight">{t('home.title')}</h1>
      </div>
      <div className="flex flex-col gap-8">
        <HomeStatsGrid
          tenantId={scopedTenantId}
          showTotalTenants={isSuperAdmin}
          showTaskCount={canReadHomeTaskCount}
          canOpenInstances={canReadProcessInstances}
          canOpenTasks={canReadTaskReview}
        />
        <div
          className={cn(
            'grid grid-cols-1 items-start gap-6',
            canReadProcessInstances && canReadHomeTaskCount && 'xl:grid-cols-[minmax(0,1fr)_360px]',
          )}
        >
          {canReadProcessInstances && <RecentInstancesTable tenantId={scopedTenantId} />}
          {canReadHomeTaskCount && <MyTasksList tenantId={scopedTenantId} />}
        </div>
      </div>
    </main>
  );
}
