'use client';

import { type ChangeEvent, type ReactNode, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, Loader2, Upload } from 'lucide-react';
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
  isOutcomeUnknown,
  type RestoreMode,
  type RestorePreview,
  uploadBackup,
} from '@/lib/restore-backup';
import { cn } from '@/lib/utils';

function ModeOption({
  mode,
  selected,
  onSelect,
  disabled,
  title,
  children,
}: {
  mode: RestoreMode;
  selected: RestoreMode;
  onSelect: (mode: RestoreMode) => void;
  disabled: boolean;
  title: string;
  children: ReactNode;
}) {
  const checked = mode === selected;
  return (
    <label
      className={cn(
        'flex cursor-pointer gap-3 rounded-lg border p-3',
        checked &&
          (mode === 'replace'
            ? 'border-destructive ring-1 ring-destructive'
            : 'border-primary ring-1 ring-primary')
      )}
    >
      <input
        type="radio"
        name="restore-mode"
        value={mode}
        checked={checked}
        disabled={disabled}
        onChange={() => onSelect(mode)}
        className="mt-1 shrink-0 self-start"
      />
      <span className="min-w-0 space-y-2">
        <span className="block font-medium text-foreground">{title}</span>
        {children}
      </span>
    </label>
  );
}

export function RestoreBackup({ disabled }: { disabled?: boolean }) {
  const t = useTranslations('settings.backup.restore');
  const tc = useTranslations('common');
  const locale = useLocale();
  const describeError = useDescribeError();
  const queryClient = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const [progress, setProgress] = useState<number | null>(null);
  const [preview, setPreview] = useState<RestorePreview | null>(null);
  const [mode, setMode] = useState<RestoreMode>('merge');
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
      const uploaded = await uploadBackup(file, setProgress);
      const isEmpty = uploaded.current.items + uploaded.current.outfits === 0;
      // An empty account loses nothing, and only a replacement brings the preferences back too.
      setMode(isEmpty ? 'replace' : 'merge');
      setPreview(uploaded);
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
      const { added } = await applyRestore(preview.uploadId, mode);
      toast.success(
        added ? t('added', { items: added.items, outfits: added.outfits }) : t('replaced')
      );
    } catch (error) {
      if (isOutcomeUnknown(error)) {
        // The server may still be at it, so the upload has to stay and "failed" could be wrong.
        toast.warning(t('unknownOutcome'), { duration: 15_000 });
      } else {
        toast.error(describeError(error, t('failed')));
        discard();
      }
    } finally {
      // After a replacement every item and outfit has a new id, so no page may start from what it
      // last showed.
      queryClient.removeQueries({ type: 'inactive' });
      void queryClient.invalidateQueries();
      setApplying(false);
      setPreview(null);
    }
  };

  const uploading = progress !== null;
  const nothingNew = preview !== null && preview.new.items + preview.new.outfits === 0;
  const losesContent = preview !== null && preview.current.items + preview.current.outfits > 0;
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
          <AlertDialogContent className="max-h-[90dvh] overflow-y-auto">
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
                  <fieldset className="space-y-2 text-left">
                    <legend className="sr-only">{t('title')}</legend>
                    <ModeOption
                      mode="merge"
                      selected={mode}
                      onSelect={setMode}
                      disabled={applying}
                      title={t('merge')}
                    >
                      <span className="block">
                        {nothingNew
                          ? t('nothingNew')
                          : t('mergeAdds', {
                              items: preview.new.items,
                              outfits: preview.new.outfits,
                            })}
                      </span>
                      <span className="block">{t('mergeKeeps')}</span>
                    </ModeOption>
                    <ModeOption
                      mode="replace"
                      selected={mode}
                      onSelect={setMode}
                      disabled={applying}
                      title={t('replace')}
                    >
                      {losesContent ? (
                        <>
                          <span className="flex gap-2 rounded-md bg-destructive/10 p-2 font-semibold text-destructive">
                            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                            <span>
                              {t('replaceLoses', {
                                items: preview.current.items,
                                outfits: preview.current.outfits,
                              })}
                            </span>
                          </span>
                          <span className="block">{t('alsoLost')}</span>
                        </>
                      ) : (
                        <span className="block">{t('replaceEmpty')}</span>
                      )}
                    </ModeOption>
                  </fieldset>
                </div>
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel disabled={applying}>{tc('cancel')}</AlertDialogCancel>
              <AlertDialogAction
                className={cn(
                  mode === 'replace' &&
                    losesContent &&
                    buttonVariants({ variant: 'destructive' })
                )}
                disabled={applying || (mode === 'merge' && nothingNew)}
                onClick={(event) => {
                  // Keeps the dialog open until the server has answered.
                  event.preventDefault();
                  void handleRestore();
                }}
              >
                {applying && <Loader2 className="h-4 w-4 animate-spin mr-2" />}
                {applying
                  ? t('restoring')
                  : mode === 'merge'
                    ? t('confirmMerge')
                    : losesContent
                      ? t('confirmReplace')
                      : t('confirmRestore')}
              </AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        )}
      </AlertDialog>
    </>
  );
}
