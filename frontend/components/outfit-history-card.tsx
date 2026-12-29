'use client';

import { useState } from 'react';
import Link from 'next/link';
import { ThumbsUp, ThumbsDown, Star, ArrowRight, Shirt, Users, ExternalLink } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { toast } from 'sonner';
import { OutfitStatusIcon, OutfitWornIcon } from '@/components/outfit-status';
import { useAcceptOutfit, useRejectOutfit, type Outfit, type WoreInsteadItem } from '@/lib/hooks/use-outfits';
import { awaitsResponse, isOutfitWorn, isUnanswered } from '@/lib/outfits/outfit-response';
import { useOccasionLabel, useTypeLabel } from '@/lib/hooks/use-translated-constants';
import { SourceBadge } from '@/components/shared/source-badge';
import Image from 'next/image';
import { useTranslations } from 'next-intl';
import { useDescribeError } from '@/lib/errors';
import { StarRatingDisplay } from '@/components/shared/star-rating';

interface OutfitHistoryCardProps {
  outfit: Outfit;
  onFeedback: () => void;
  onPreview?: () => void;
}

export function OutfitHistoryCard({ outfit, onFeedback, onPreview }: OutfitHistoryCardProps) {
  const typeLabel = useTypeLabel();
  const t = useTranslations('history.card');
  const occasionLabel = useOccasionLabel();
  const acceptOutfit = useAcceptOutfit();
  const rejectOutfit = useRejectOutfit();
  const describeError = useDescribeError();
  const [previewItem, setPreviewItem] = useState<WoreInsteadItem | null>(null);

  const handleAccept = async () => {
    try {
      await acceptOutfit.mutateAsync(outfit.id);
      toast.success(t('outfitAccepted'));
    } catch (error) {
      toast.error(describeError(error, t('acceptFailed')));
    }
  };

  const handleReject = async () => {
    try {
      await rejectOutfit.mutateAsync(outfit.id);
      toast.success(t('outfitDismissed'));
    } catch (error) {
      toast.error(describeError(error, t('dismissFailed')));
    }
  };

  const isWorn = isOutfitWorn(outfit);
  const canRespond = awaitsResponse(outfit);
  const canRate = (outfit.status === 'accepted' || isWorn) && outfit.feedback?.actually_worn !== false;

  return (
    <Card className="overflow-hidden h-full flex flex-col">
      <CardContent className="p-3 flex flex-col flex-1">
        {/* Header with source badge and status */}
        <div className="flex items-center justify-between mb-2">
          <SourceBadge source={outfit.source} />
          <div className="flex items-center gap-1.5">
            <Badge variant="secondary" className="capitalize text-xs">
              {occasionLabel(outfit.occasion)}
            </Badge>
            {isWorn && isUnanswered(outfit) ? (
              <OutfitWornIcon />
            ) : (
              <OutfitStatusIcon status={outfit.status} />
            )}
          </div>
        </div>

        {/* Item thumbnails - clickable to preview */}
        <button
          type="button"
          onClick={onPreview}
          className="flex gap-2 text-left w-full group"
        >
          {outfit.items.map((item) => (
            <div
              key={item.id}
              className="w-16 h-16 rounded-lg bg-muted overflow-hidden relative border shadow-sm group-hover:shadow-md transition-shadow"
            >
              {item.thumbnail_url ? (
                <Image
                  src={item.thumbnail_url}
                  alt={item.name || typeLabel(item.type)}
                  fill
                  className="object-cover"
                  sizes="64px"
                />
              ) : (
                <div className="w-full h-full flex items-center justify-center text-xs text-muted-foreground">
                  {typeLabel(item.type)}
                </div>
              )}
            </div>
          ))}
        </button>

        {/* Inline feedback display */}
        {outfit.feedback && (outfit.feedback.rating || outfit.feedback.comment) && (
          <div className="mt-2 pt-2 border-t">
            <div className="flex items-center gap-2">
              {outfit.feedback.rating && (
                <StarRatingDisplay value={outfit.feedback.rating} />
              )}
              {outfit.feedback.comment && (
                <p className="text-xs text-muted-foreground truncate flex-1">
                  &ldquo;{outfit.feedback.comment}&rdquo;
                </p>
              )}
            </div>
          </div>
        )}

        {/* Wore instead display */}
        {outfit.feedback?.actually_worn === false && (
          <div className="mt-2 pt-2 border-t">
            <div className="flex items-center gap-2 text-xs text-muted-foreground mb-2">
              <span>{t('didntWearThis')}</span>
              {outfit.feedback.wore_instead_items && outfit.feedback.wore_instead_items.length > 0 && (
                <>
                  <ArrowRight className="h-3 w-3" />
                  <span className="text-foreground font-medium">{t('woreInstead')}</span>
                </>
              )}
            </div>
            {outfit.feedback.wore_instead_items && outfit.feedback.wore_instead_items.length > 0 && (
              <div className="flex gap-2 flex-wrap">
                {outfit.feedback.wore_instead_items.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => setPreviewItem(item)}
                    className="w-14 h-14 rounded-lg bg-muted overflow-hidden relative border hover:ring-2 ring-primary transition-all"
                    title={item.name || typeLabel(item.type)}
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
                      <div className="w-full h-full flex items-center justify-center">
                        <Shirt className="h-5 w-5 text-muted-foreground" />
                      </div>
                    )}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}

        {/* Family ratings summary */}
        {outfit.family_rating_count != null && outfit.family_rating_count > 0 && (
          <div className="mt-2 pt-2 border-t">
            <div className="flex items-center gap-2 text-xs">
              <Users className="h-3.5 w-3.5 text-muted-foreground" />
              <span className="text-muted-foreground">{t('familyLabel')}</span>
              <StarRatingDisplay value={Math.round(outfit.family_rating_average ?? 0)} />
              <span className="text-muted-foreground">
                ({outfit.family_rating_count})
              </span>
            </div>
          </div>
        )}

        {/* Details section */}
        {(outfit.reasoning || outfit.style_notes || (outfit.highlights && outfit.highlights.length > 0)) && (
          <div className="mt-2 space-y-2 text-xs flex-1">
            {outfit.reasoning && (
              <p className="font-medium text-foreground">{outfit.reasoning}</p>
            )}
            {outfit.highlights && outfit.highlights.length > 0 && (
              <ul className="space-y-0.5">
                {outfit.highlights.map((highlight, index) => (
                  <li key={index} className="flex items-start gap-1.5 text-muted-foreground">
                    <span className="text-primary mt-0.5">•</span>
                    <span>{highlight}</span>
                  </li>
                ))}
              </ul>
            )}
            {outfit.style_notes && (
              <div className="p-2 bg-muted rounded border">
                <p className="text-muted-foreground">
                  <span className="font-medium text-foreground">{t('tip')}</span> {outfit.style_notes}
                </p>
              </div>
            )}
          </div>
        )}

        {/* Action buttons - pushed to bottom */}
        <div className="mt-auto pt-3">
          {canRespond && (
            <div className="flex gap-2">
              <Button
                size="sm"
                variant="outline"
                className="flex-1 h-8 text-xs"
                onClick={handleReject}
                disabled={rejectOutfit.isPending}
              >
                <ThumbsDown className="h-3 w-3 mr-1" />
                {t('dismiss')}
              </Button>
              <Button
                size="sm"
                className="flex-1 h-8 text-xs"
                onClick={handleAccept}
                disabled={acceptOutfit.isPending}
              >
                <ThumbsUp className="h-3 w-3 mr-1" />
                {t('accept')}
              </Button>
            </div>
          )}

          {canRate && (
            <Button
              size="sm"
              variant="outline"
              className="w-full h-8 text-xs"
              onClick={onFeedback}
            >
              <Star className="h-3 w-3 mr-1" />
              {outfit.feedback?.rating ? t('update') : t('rate')}
            </Button>
          )}
        </div>
      </CardContent>

      {/* Wore instead item preview modal */}
      <Dialog open={!!previewItem} onOpenChange={(open) => !open && setPreviewItem(null)}>
        <DialogContent className="sm:max-w-md p-0 overflow-hidden [&>button]:hidden">
          <DialogHeader className="p-4 pb-2">
            <DialogTitle>{previewItem?.name || previewItem?.type || t('itemFallback')}</DialogTitle>
          </DialogHeader>
          <div className="relative bg-muted">
            <Link href={`/dashboard/wardrobe?item=${previewItem?.id}`} className="block">
              <div className="relative aspect-square w-full max-h-[350px]">
                {previewItem?.thumbnail_url ? (
                  <Image
                    src={previewItem.thumbnail_url}
                    alt={previewItem.name || typeLabel(previewItem.type)}
                    fill
                    className="object-contain"
                    sizes="(max-width: 448px) 100vw, 448px"
                  />
                ) : (
                  <div className="w-full h-full flex items-center justify-center">
                    <Shirt className="h-16 w-16 text-muted-foreground" />
                  </div>
                )}
              </div>
            </Link>
          </div>
          <div className="p-4 pt-2 space-y-3">
            <Badge variant="secondary" className="capitalize">
              {previewItem?.type}
            </Badge>
            <Button variant="outline" size="sm" className="w-full h-8 text-xs gap-1.5" asChild>
              <Link href={`/dashboard/wardrobe?item=${previewItem?.id}`}>
                <ExternalLink className="h-3 w-3" />
                {t('viewItemDetails')}
              </Link>
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </Card>
  );
}
