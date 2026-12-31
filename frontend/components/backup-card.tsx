'use client';

import { useState } from 'react';
import { Archive, Download, Loader2 } from 'lucide-react';
import { useTranslations } from 'next-intl';
import { toast } from 'sonner';

import { RestoreBackup } from '@/components/restore-backup';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { api } from '@/lib/api';
import { saveBlob } from '@/lib/download';
import { useDescribeError } from '@/lib/errors';

export function BackupCard() {
  const t = useTranslations('settings.backup');
  const describeError = useDescribeError();
  const [busy, setBusy] = useState(false);

  const handleDownload = async () => {
    setBusy(true);
    try {
      const { blob, filename } = await api.getFile('/users/me/backup', 'wardrowbe-backup.zip');
      saveBlob(blob, filename);
      toast.success(t('downloaded', { filename }));
    } catch (error) {
      toast.error(describeError(error, t('failed')));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Archive className="h-5 w-5" />
          {t('title')}
        </CardTitle>
        <CardDescription>{t('description')}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="space-y-2 text-sm text-muted-foreground">
          <p>{t('notEncrypted')}</p>
          <p className="font-medium text-foreground">{t('notIncluded')}</p>
          <ul className="list-disc space-y-1 pl-5">
            <li>{t('excludedKeys')}</li>
            <li>{t('excludedNotifications')}</li>
            <li>{t('excludedFamily')}</li>
            <li>{t('excludedAccount')}</li>
          </ul>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={handleDownload} disabled={busy}>
            {busy ? (
              <Loader2 className="h-4 w-4 animate-spin mr-2" />
            ) : (
              <Download className="h-4 w-4 mr-2" />
            )}
            {busy ? t('preparing') : t('download')}
          </Button>
          <RestoreBackup disabled={busy} />
        </div>
      </CardContent>
    </Card>
  );
}
