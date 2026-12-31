'use client';

import { type ChangeEvent, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Loader2, Upload } from 'lucide-react';
import { useLocale, useTranslations } from 'next-intl';
import { toast } from 'sonner';

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog';
import { Button, buttonVariants } from '@/components/ui/button';
import { useDescribeError } from '@/lib/errors';
import {
  applyRestore,
  discardUpload,
  type RestorePreview,
  uploadBackup,
} from '@/lib/restore-backup';

export function RestoreBackup({ disabled }: { disabled?: boolean }) {
  const t = useTranslations('settings.backup.restore');
  const tc = useTranslations('common');
  const locale = useLocale();
  const describeError = useDescribeError();
  const queryClient = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [progress, setProgress] = useState<number | null>(null);
  const [preview, setPreview] = useState<RestorePreview | null>(null);
  const [applying, setApplying] = useState(false);

  // An upload left on the server is removed by the next one, or after a day.
  const discard = () => void discardUpload().catch(() => undefined);

  const handleFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    // Cleared so that choosing the same file again still fires a change.
    event.target.value = '';
    if (!file) return;
    setProgress(0);
    try {
      setPreview(await uploadBackup(file, setProgress));
    } catch (error) {
      toast.error(describeError(error, t('failed')));
      discard();
    } finally {
      setProgress(null);
    }
  };

  const handleOpenChange = (open: boolean) => {
    if (open || applying) return;
    setPreview(null);
    discard();
  };

  const handleRestore = async () => {
    if (!preview) return;
    setApplying(true);
    try {
      await applyRestore(preview.uploadId);
      toast.success(t('done'));
      // Every item and outfit has a new id, so pages must not start from what they last showed.
      queryClient.removeQueries({ type: 'inactive' });
      void queryClient.invalidateQueries();
    } catch (error) {
      toast.error(describeError(error, t('failed')));
      discard();
    } finally {
      setApplying(false);
      setPreview(null);
    }
  };

  const uploading = progress !== null;
  return (
    <>
      <input
        ref={input}
        type="file"
        accept=".zip,application/zip"
        className="hidden"
        aria-label={t('choose')}
        onChange={handleFile}
      />
      <Button
        variant="outline"
        onClick={() => input.current?.click()}
        disabled={disabled || uploading}
      >
        {uploading ? (
          <Loader2 className="h-4 w-4 animate-spin mr-2" />
        ) : (
          <Upload className="h-4 w-4 mr-2" />
        )}
        {uploading ? t('uploading', { percent: progress }) : t('choose')}
      </Button>

      <AlertDialog open={preview !== null} onOpenChange={handleOpenChange}>
        {preview && (
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>{t('title')}</AlertDialogTitle>
              <AlertDialogDescription asChild>
                <div className="space-y-3">
                  <p>
                    {t('inBackup', {
                      items: preview.backup.items,
                      outfits: preview.backup.outfits,
                      photos: preview.backup.photos,
                    })}
                    {preview.backup.created_at &&
                      ` ${t('madeOn', {
                        date: new Intl.DateTimeFormat(locale, {
                          dateStyle: 'long',
                          timeStyle: 'short',
                        }).format(new Date(preview.backup.created_at)),
                      })}`}
                  </p>
                  {preview.backup.missing_photos > 0 && (
                    <p>{t('missingPhotos', { count: preview.backup.missing_photos })}</p>
                  )}
                  <p className="font-medium text-foreground">
                    {t('replaces', {
                      items: preview.current.items,
                      outfits: preview.current.outfits,
                    })}
                  </p>
                  <p>{t('alsoLost')}</p>
                </div>
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel disabled={applying}>{tc('cancel')}</AlertDialogCancel>
              <AlertDialogAction
                className={buttonVariants({ variant: 'destructive' })}
                disabled={applying}
                onClick={(event) => {
                  // Keeps the dialog open until the server has answered.
                  event.preventDefault();
                  void handleRestore();
                }}
              >
                {applying && <Loader2 className="h-4 w-4 animate-spin mr-2" />}
                {applying ? t('restoring') : t('confirm')}
              </AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        )}
      </AlertDialog>
    </>
  );
}
