'use client';

import { useRef } from 'react';
import { ImagePlus, Loader2, RefreshCw, Trash2 } from 'lucide-react';
import { useTranslations } from 'next-intl';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
import { useDescribeError } from '@/lib/errors';
import { ACCEPTED_IMAGE_INPUT } from '@/lib/image-types';
import {
  useRemoveOutfitPhoto,
  useSetOutfitPhoto,
  type OutfitPhotoKind,
} from '@/lib/hooks/use-studio';
import type { Outfit } from '@/lib/types';

interface OutfitPhotosProps {
  outfit: Outfit;
  title: string;
}

/**
 * The outfit's two photos side by side: the look laid out, and one taken wearing it. Each
 * can be added, changed or removed here, also on an outfit already worn.
 */
export function OutfitPhotos({ outfit, title }: OutfitPhotosProps) {
  const t = useTranslations('outfits');
  return (
    <div>
      <h2 className="text-sm font-semibold text-muted-foreground mb-3 uppercase tracking-wide">
        {t('detail.photos')}
      </h2>
      <div className="grid grid-cols-2 gap-3">
        <PhotoSlot
          outfitId={outfit.id}
          kind="look"
          label={t('photo.look')}
          addLabel={t('photo.addLook')}
          alt={t('detail.photoAlt', { title })}
          url={outfit.photo_url ?? null}
          shownUrl={outfit.photo_medium_url ?? outfit.photo_url ?? null}
        />
        <PhotoSlot
          outfitId={outfit.id}
          kind="worn"
          label={t('photo.worn')}
          addLabel={t('photo.addWorn')}
          alt={t('photo.wornAlt', { title })}
          url={outfit.worn_photo_url ?? null}
          shownUrl={outfit.worn_photo_medium_url ?? outfit.worn_photo_url ?? null}
        />
      </div>
    </div>
  );
}

interface PhotoSlotProps {
  outfitId: string;
  kind: OutfitPhotoKind;
  label: string;
  addLabel: string;
  alt: string;
  /** The full-size photo, opened from the shown one. */
  url: string | null;
  shownUrl: string | null;
}

function PhotoSlot({ outfitId, kind, label, addLabel, alt, url, shownUrl }: PhotoSlotProps) {
  const t = useTranslations('outfits.photo');
  const describeError = useDescribeError();
  const input = useRef<HTMLInputElement>(null);
  const setPhoto = useSetOutfitPhoto();
  const removePhoto = useRemoveOutfitPhoto();
  const busy = setPhoto.isPending || removePhoto.isPending;

  const upload = (file: File) =>
    setPhoto.mutate(
      { id: outfitId, kind, file },
      {
        onSuccess: () => toast.success(t('saved')),
        onError: (error) => toast.error(describeError(error, t('uploadError'))),
      }
    );

  const remove = () => {
    if (!confirm(t('removeConfirm'))) return;
    removePhoto.mutate(
      { id: outfitId, kind },
      {
        onSuccess: () => toast.success(t('removed')),
        onError: (error) => toast.error(describeError(error, t('removeError'))),
      }
    );
  };

  return (
    <div className="min-w-0">
      <p className="text-xs text-muted-foreground mb-1">{label}</p>
      <input
        ref={input}
        type="file"
        accept={ACCEPTED_IMAGE_INPUT}
        className="hidden"
        data-testid={`outfit-photo-input-${kind}`}
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file) upload(file);
          e.target.value = '';
        }}
      />
      <div className="relative">
        {url && shownUrl ? (
          <a href={url} target="_blank" rel="noopener noreferrer" className="block">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img
              src={shownUrl}
              alt={alt}
              className="block max-h-[50vh] w-full rounded-lg border bg-muted object-contain"
            />
          </a>
        ) : (
          <button
            type="button"
            onClick={() => input.current?.click()}
            disabled={busy}
            className="flex aspect-[3/4] w-full flex-col items-center justify-center gap-2 rounded-lg border border-dashed px-3 text-center text-sm text-muted-foreground hover:bg-muted/50"
          >
            <ImagePlus className="h-5 w-5" />
            {addLabel}
          </button>
        )}
        {busy && (
          <div className="absolute inset-0 flex items-center justify-center rounded-lg bg-background/70">
            <Loader2 className="h-5 w-5 animate-spin" />
          </div>
        )}
      </div>
      {url && (
        <div className="mt-1 flex flex-wrap gap-1">
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => input.current?.click()}>
            <RefreshCw className="mr-1 h-4 w-4" />
            {t('change')}
          </Button>
          <Button size="sm" variant="ghost" disabled={busy} onClick={remove}>
            <Trash2 className="mr-1 h-4 w-4" />
            {t('remove')}
          </Button>
        </div>
      )}
    </div>
  );
}
