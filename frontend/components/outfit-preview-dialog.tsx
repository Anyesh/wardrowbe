'use client';

import { useState } from 'react';
import Link from 'next/link';
import { CalendarDays, ChevronLeft, ChevronRight, X, RotateCcw, RotateCw, Loader2, Users, Star, ExternalLink } from 'lucide-react';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
} from '@/components/ui/dialog';
import { Badge } from '@/components/ui/badge';
import { type Outfit } from '@/lib/hooks/use-outfits';
import { useCurrentFamilyMember, useFamily } from '@/lib/hooks/use-family';
import { useRotateImage } from '@/lib/hooks/use-items';
import type { Item } from '@/lib/types';
import { FamilyRatingForm, FamilyRatingsDisplay } from '@/components/family-ratings';
import { toast } from 'sonner';
import Image from 'next/image';
import { useLocale, useTranslations } from 'next-intl';
import { formatShortDate } from '@/lib/utils';
import { useOccasionLabel, useSubtypeLabel, useTypeLabel } from '@/lib/hooks/use-translated-constants';

export type OutfitPreview = Pick<
  Outfit,
  | 'id'
  | 'items'
  | 'occasion'
  | 'scheduled_for'
  | 'reasoning'
  | 'highlights'
  | 'style_notes'
  | 'family_ratings'
  | 'family_rating_average'
  | 'family_rating_count'
>;

interface OutfitPreviewDialogProps {
  outfit: OutfitPreview;
  open: boolean;
  onClose: () => void;
  isOwner?: boolean;
}

export function OutfitPreviewDialog({ outfit, open, onClose, isOwner = true }: OutfitPreviewDialogProps) {
  const typeLabel = useTypeLabel();
  const t = useTranslations('suggest.outfitPreview');
  const ts = useTranslations('suggest');
  const tc = useTranslations('common');
  const locale = useLocale();
  const subtypeLabel = useSubtypeLabel();
  const occasionLabel = useOccasionLabel();
  const [currentIndex, setCurrentIndex] = useState(0);
  const [rotatedPhotos, setRotatedPhotos] = useState<Record<string, Pick<Item, 'image_url' | 'thumbnail_url'>>>({});
  const [showRatingForm, setShowRatingForm] = useState(false);
  const items = outfit.items.map((item) => ({ ...item, ...rotatedPhotos[item.id] }));
  const rotateImage = useRotateImage();
  const { data: family } = useFamily();
  const { member: currentMember } = useCurrentFamilyMember(family);
  const isInFamily = !!family && !!currentMember;
  const canRate = isInFamily && !isOwner;
  const myRating = outfit.family_ratings?.find((r) => r.user_id === currentMember?.id);

  const currentItem = items[currentIndex];

  const goToPrev = () => {
    setCurrentIndex((prev) => (prev === 0 ? items.length - 1 : prev - 1));
  };

  const goToNext = () => {
    setCurrentIndex((prev) => (prev === items.length - 1 ? 0 : prev + 1));
  };

  const handleRotate = async (direction: 'cw' | 'ccw') => {
    try {
      const rotated = await rotateImage.mutateAsync({ id: currentItem.id, direction });
      setRotatedPhotos((photos) => ({
        ...photos,
        [rotated.id]: { image_url: rotated.image_url, thumbnail_url: rotated.thumbnail_url },
      }));
      toast.success(t('imageRotated'));
    } catch {
      toast.error(t('rotateFailed'));
    }
  };

  if (!currentItem) return null;

  return (
    <Dialog open={open} onOpenChange={(isOpen) => !isOpen && onClose()}>
      <DialogContent className="max-w-lg p-0 overflow-hidden max-h-[90vh] flex flex-col [&>button]:hidden">
        {/* Header - sticky */}
        <div className="flex items-center justify-between p-4 pb-2 border-b flex-shrink-0">
          <div>
            <h2 className="text-lg font-semibold">{t('title', { occasion: occasionLabel(outfit.occasion) })}</h2>
            <div className="flex items-center gap-2 mt-0.5">
              {outfit.scheduled_for && (
                <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
                  <CalendarDays className="h-3 w-3" />
                  {formatShortDate(outfit.scheduled_for, locale)}
                </span>
              )}
              <span className="text-xs text-muted-foreground">
                {currentIndex + 1} / {items.length}
              </span>
            </div>
          </div>
          <Button
            variant="ghost"
            size="icon"
            onClick={onClose}
            className="rounded-full -mr-2"
            aria-label={tc('close')}
          >
            <X className="h-5 w-5" />
          </Button>
        </div>

        {/* Scrollable content */}
        <div className="flex-1 overflow-y-auto overscroll-contain">
          {/* Main image area */}
          <div className="relative bg-muted">
            <Link href={`/dashboard/wardrobe?item=${currentItem.id}`} className="block">
              {/* Image - smaller on mobile */}
              <div className="relative aspect-square w-full max-h-[280px] sm:max-h-[350px]">
                {currentItem.image_url ? (
                  <Image
                    key={currentItem.id}
                    src={currentItem.image_url}
                    alt={currentItem.name || typeLabel(currentItem.type)}
                    fill
                    className="object-contain"
                    sizes="(max-width: 512px) 100vw, 512px"
                    priority
                  />
                ) : (
                  <div className="w-full h-full flex items-center justify-center text-muted-foreground">
                    {t('noImage')}
                  </div>
                )}
              </div>
            </Link>

            {/* Navigation arrows */}
            {items.length > 1 && (
              <>
                <Button
                  variant="ghost"
                  size="icon"
                  className="absolute left-2 top-1/2 -translate-y-1/2 bg-background/80 hover:bg-background/90 rounded-full"
                  onClick={goToPrev}
                  aria-label={t('previousItem')}
                >
                  <ChevronLeft className="h-6 w-6" />
                </Button>
                <Button
                  variant="ghost"
                  size="icon"
                  className="absolute right-2 top-1/2 -translate-y-1/2 bg-background/80 hover:bg-background/90 rounded-full"
                  onClick={goToNext}
                  aria-label={t('nextItem')}
                >
                  <ChevronRight className="h-6 w-6" />
                </Button>
              </>
            )}
          </div>

          {/* Item details */}
          <div className="p-4 space-y-3">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 flex-wrap">
                <Badge variant="secondary" className="capitalize">
                  {typeLabel(currentItem.type)}
                </Badge>
                {currentItem.subtype && (
                  <Badge variant="outline" className="capitalize">
                    {subtypeLabel(currentItem.subtype)}
                  </Badge>
                )}
                {currentItem.primary_color && (
                  <Badge
                    variant="outline"
                    className="capitalize"
                    style={{
                      borderColor: currentItem.primary_color,
                      backgroundColor: `${currentItem.primary_color}20`,
                    }}
                  >
                    {currentItem.primary_color}
                  </Badge>
                )}
              </div>
              {/* Rotate buttons */}
              <div className="flex items-center gap-1">
                <Button
                  variant="ghost"
                  size="icon"
                  onClick={() => handleRotate('ccw')}
                  disabled={rotateImage.isPending}
                  title={t('rotateLeft')}
                  aria-label={t('rotateLeft')}
                  className="h-8 w-8"
                >
                  {rotateImage.isPending ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <RotateCcw className="h-4 w-4" />
                  )}
                </Button>
                <Button
                  variant="ghost"
                  size="icon"
                  onClick={() => handleRotate('cw')}
                  disabled={rotateImage.isPending}
                  title={t('rotateRight')}
                  aria-label={t('rotateRight')}
                  className="h-8 w-8"
                >
                  {rotateImage.isPending ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <RotateCw className="h-4 w-4" />
                  )}
                </Button>
              </div>
            </div>
            {currentItem.name && (
              <p className="font-medium break-words">{currentItem.name}</p>
            )}
            <Button variant="outline" size="sm" className="h-7 text-xs gap-1.5 mt-1" asChild>
              <Link href={`/dashboard/wardrobe?item=${currentItem.id}`}>
                <ExternalLink className="h-3 w-3" />
                {t('viewItemDetails')}
              </Link>
            </Button>
          </div>

          {/* Thumbnail strip */}
          {items.length > 1 && (
            <div className="border-t p-3">
              <div className="flex gap-2 overflow-x-auto">
                {items.map((item, index) => (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => setCurrentIndex(index)}
                    className={`relative w-14 h-14 rounded overflow-hidden flex-shrink-0 border-2 transition-colors ${
                      index === currentIndex
                        ? 'border-primary'
                        : 'border-transparent hover:border-muted-foreground/50'
                    }`}
                  >
                    {item.thumbnail_url ? (
                      <Image
                        src={item.thumbnail_url}
                        alt={item.name || typeLabel(item.type)}
                        fill
                        className="object-cover"
                        sizes="56px"
                      />
                    ) : (
                      <div className="w-full h-full bg-muted flex items-center justify-center text-xs text-muted-foreground">
                        {item.type.charAt(0).toUpperCase()}
                      </div>
                    )}
                  </button>
                ))}
              </div>
            </div>
          )}

          {/* Outfit details section */}
          {(outfit.reasoning || outfit.highlights || outfit.style_notes) && (
            <div className="border-t p-4 space-y-3">
              {outfit.reasoning && (
                <p className="font-medium text-foreground break-words">{outfit.reasoning}</p>
              )}
              {outfit.highlights && outfit.highlights.length > 0 && (
                <ul className="space-y-1.5">
                  {outfit.highlights.map((highlight, index) => (
                    <li key={index} className="flex items-start gap-2 text-sm text-muted-foreground">
                      <span className="text-primary mt-0.5">•</span>
                      <span>{highlight}</span>
                    </li>
                  ))}
                </ul>
              )}
              {outfit.style_notes && (
                <div className="p-3 bg-muted rounded-lg border">
                  <p className="text-sm text-muted-foreground break-words">
                    <span className="font-medium text-foreground">{ts('tip')}</span> {outfit.style_notes}
                  </p>
                </div>
              )}
            </div>
          )}

          {/* Family ratings section */}
          {isInFamily && (
            <div className="border-t p-4 space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="text-sm font-semibold flex items-center gap-2">
                  <Users className="h-4 w-4" />
                  {t('familyRatings.title')}
                  {outfit.family_rating_count != null && outfit.family_rating_count > 0 && (
                    <span className="text-muted-foreground font-normal">
                      {t.rich('familyRatings.average', {
                        rating: outfit.family_rating_average?.toFixed(1) ?? '',
                        star: () => (
                          <Star className="h-3 w-3 inline fill-yellow-400 text-yellow-400" />
                        ),
                      })}
                    </span>
                  )}
                </h3>
                {canRate && !showRatingForm && !myRating && (
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => setShowRatingForm(true)}
                    className="h-7 text-xs"
                  >
                    <Star className="h-3 w-3 mr-1" />
                    {t('familyRatings.rate')}
                  </Button>
                )}
              </div>

              {canRate && (showRatingForm || myRating) && (
                <FamilyRatingForm
                  outfitId={outfit.id}
                  existingRating={myRating ?? undefined}
                  onSuccess={() => setShowRatingForm(false)}
                />
              )}

              {outfit.family_ratings && outfit.family_ratings.length > 0 && (
                <FamilyRatingsDisplay
                  ratings={outfit.family_ratings}
                  outfitId={outfit.id}
                  currentUserId={canRate ? currentMember?.id : undefined}
                />
              )}

              {(!outfit.family_ratings || outfit.family_ratings.length === 0) && !canRate && (
                <p className="text-xs text-muted-foreground">
                  {t('familyRatings.noRatings')}
                </p>
              )}
              {(!outfit.family_ratings || outfit.family_ratings.length === 0) && canRate && !showRatingForm && !myRating && (
                <p className="text-xs text-muted-foreground">
                  {t('familyRatings.noRatingsPrompt')}
                </p>
              )}
            </div>
          )}
        </div>

        {/* Close button at bottom - always visible */}
        <div className="border-t p-3 flex-shrink-0">
          <Button variant="outline" className="w-full" onClick={onClose}>
            {tc('close')}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
