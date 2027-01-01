'use client';

import { BookmarkPlus, Check, Loader2, Shirt } from 'lucide-react';
import { useTranslations } from 'next-intl';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
import { useDescribeError } from '@/lib/errors';
import { OCCASION_VALUES } from '@/lib/generated/garment-vocabulary';
import { useCreateStudioOutfit, useWearToday } from '@/lib/hooks/use-studio';
import { useUserToday } from '@/lib/hooks/use-user';
import { isNewMix, wornOn } from '@/lib/outfits/kiosk-slots';
import type { Outfit } from '@/lib/types';

interface KioskActionProps {
  outfit: Outfit;
  /** Every outfit, worn copies included, to tell whether this one is already worn today. */
  history: readonly Outfit[];
  /** The day it was last marked here, before the history has it. */
  markedOn: string | null;
  onSaved: (outfit: Outfit) => void;
  onWorn: (day: string) => void;
}

/** Marks the outfit as worn today, or saves it first when the garments make a new one. */
export function KioskAction({ outfit, history, markedOn, onSaved, onWorn }: KioskActionProps) {
  const t = useTranslations('kiosk');
  const describeError = useDescribeError();
  const today = useUserToday()();
  const wear = useWearToday(outfit.id);
  const create = useCreateStudioOutfit();

  const isNew = isNewMix(outfit);
  const worn = !isNew && (markedOn === today || wornOn(history, outfit, today));
  const pending = wear.isPending || create.isPending;

  const copy = {
    items: outfit.items.map((item) => item.id),
    // A pairing carries an occasion of its own that a saved outfit cannot have.
    occasion: OCCASION_VALUES.some((value) => value === outfit.occasion) ? outfit.occasion : 'casual',
    seasons: outfit.seasons,
  };

  const handleSave = async () => {
    try {
      onSaved(await create.mutateAsync(copy));
      toast.success(t('saved'));
    } catch (error) {
      toast.error(describeError(error, t('saveError')));
    }
  };

  const handleWear = async () => {
    try {
      if (outfit.scheduled_for) {
        // Only a lookbook outfit can be worn again; one with a date gets a worn copy instead.
        await create.mutateAsync({
          ...copy,
          name: outfit.name ?? undefined,
          scheduled_for: today,
          mark_worn: true,
        });
      } else {
        await wear.mutateAsync({ scheduled_for: today });
      }
      onWorn(today);
      toast.success(t('wearLogged'));
    } catch (error) {
      toast.error(describeError(error, t('wearError')));
    }
  };

  const Icon = pending ? Loader2 : isNew ? BookmarkPlus : worn ? Check : Shirt;
  return (
    <Button
      size="lg"
      variant={worn ? 'outline' : 'default'}
      className="shrink-0 px-5"
      disabled={pending || worn}
      onClick={isNew ? handleSave : handleWear}
    >
      <Icon className={pending ? 'mr-2 h-5 w-5 animate-spin' : 'mr-2 h-5 w-5'} aria-hidden="true" />
      {isNew ? t('save') : worn ? t('wornToday') : t('wear')}
    </Button>
  );
}
