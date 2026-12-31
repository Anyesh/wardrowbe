'use client';

import { type FormEvent, useState } from 'react';
import { useTranslations } from 'next-intl';
import { CalendarDays, Loader2 } from 'lucide-react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { useDescribeError } from '@/lib/errors';
import { useCalendar, useConnectCalendar, useDisconnectCalendar } from '@/lib/hooks/use-calendar';

export function CalendarCard() {
  const t = useTranslations('calendar');
  const describeError = useDescribeError();
  const { data: calendar } = useCalendar();
  const connect = useConnectCalendar();
  const disconnect = useDisconnectCalendar();
  const [url, setUrl] = useState('');
  const connected = !!calendar && calendar.status !== 'not_connected';

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    try {
      await connect.mutateAsync(url.trim());
      setUrl('');
      toast.success(t('connected'));
    } catch (error) {
      toast.error(describeError(error, t('connectFailed')));
    }
  };

  const remove = async () => {
    try {
      await disconnect.mutateAsync();
    } catch (error) {
      toast.error(describeError(error, t('disconnectFailed')));
    }
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <CalendarDays className="h-5 w-5" />
          {t('title')}
        </CardTitle>
        <CardDescription>{t('description')}</CardDescription>
      </CardHeader>
      <CardContent>
        {connected ? (
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p className="text-sm">
              {calendar.status === 'connected' ? t('isConnected') : t('unavailable')}
            </p>
            <Button variant="outline" onClick={remove} disabled={disconnect.isPending}>
              {disconnect.isPending && <Loader2 className="h-4 w-4 mr-2 animate-spin" />}
              {t('disconnect')}
            </Button>
          </div>
        ) : (
          <form onSubmit={submit} className="space-y-2">
            <Label htmlFor="calendar-url">{t('address')}</Label>
            <div className="flex flex-col sm:flex-row gap-2">
              {/* A password field, because the address works like one. */}
              <Input
                id="calendar-url"
                type="password"
                autoComplete="off"
                maxLength={2000}
                placeholder="https://"
                value={url}
                onChange={(event) => setUrl(event.target.value)}
              />
              <Button type="submit" disabled={!url.trim() || connect.isPending}>
                {connect.isPending && <Loader2 className="h-4 w-4 mr-2 animate-spin" />}
                {t('connect')}
              </Button>
            </div>
            <p className="text-xs text-muted-foreground">{t('addressHint')}</p>
          </form>
        )}
      </CardContent>
    </Card>
  );
}
