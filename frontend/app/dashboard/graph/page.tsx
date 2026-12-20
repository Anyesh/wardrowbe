'use client';

import { useState } from 'react';
import { Network, RefreshCw } from 'lucide-react';
import { useTranslations } from 'next-intl';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { Skeleton } from '@/components/ui/skeleton';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { GraphGaps } from '@/components/graph/graph-gaps';
import { GraphLooks } from '@/components/graph/graph-looks';
import { useDescribeError } from '@/lib/errors';
import { useGraphStatus, useResyncGraph } from '@/lib/hooks/use-graph';

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <Card>
      <CardContent className="p-4">
        <p className="text-2xl font-bold">{value}</p>
        <p className="text-sm text-muted-foreground">{label}</p>
      </CardContent>
    </Card>
  );
}

export default function GraphPage() {
  const t = useTranslations('graph');
  const describeError = useDescribeError();
  const [tab, setTab] = useState('looks');
  const { data: status, isLoading, error } = useGraphStatus();
  const resync = useResyncGraph();

  // The server answers 503 GRAPH_ENGINE_DISABLED on every graph route while the engine is off.
  const disabled = status?.enabled === false || (!!error && !status);

  if (isLoading) return <Skeleton className="h-64 w-full" />;

  if (disabled || !status) {
    return (
      <div className="flex flex-col items-center px-4 py-16 text-center">
        <div className="mb-4 rounded-full bg-muted p-6">
          <Network className="h-12 w-12 text-muted-foreground" aria-hidden="true" />
        </div>
        <h2 className="mb-2 text-lg font-semibold">{t('disabled.title')}</h2>
        <p className="max-w-sm text-muted-foreground">{t('disabled.description')}</p>
      </div>
    );
  }

  const onResync = () =>
    resync.mutate(undefined, {
      onSuccess: (result) => toast.success(t('actions.resynced', { count: result.queued })),
      onError: (err) => toast.error(describeError(err, t('actions.resyncError'))),
    });

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold">{t('title')}</h1>
          <p className="text-muted-foreground">{t('subtitle')}</p>
        </div>
        <Button variant="outline" onClick={onResync} disabled={resync.isPending}>
          <RefreshCw className="mr-2 h-4 w-4" aria-hidden="true" />
          {t('actions.resync')}
        </Button>
      </div>

      <div className="grid grid-cols-3 gap-4">
        <Stat label={t('status.eligible')} value={status.eligible_items} />
        <Stat label={t('status.profiled')} value={status.profiled_items} />
        <Stat label={t('status.edges')} value={status.edges} />
      </div>

      <Tabs value={tab} onValueChange={setTab}>
        <TabsList>
          <TabsTrigger value="looks">{t('tabs.looks')}</TabsTrigger>
          <TabsTrigger value="gaps">{t('tabs.gaps')}</TabsTrigger>
        </TabsList>
        <TabsContent value="looks">
          <GraphLooks />
        </TabsContent>
        <TabsContent value="gaps">{tab === 'gaps' && <GraphGaps />}</TabsContent>
      </Tabs>
    </div>
  );
}
