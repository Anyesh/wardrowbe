"use client";

import { useId } from "react";
import Image from "next/image";
import Link from "next/link";
import { Shirt } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import { useInfiniteOutfits } from "@/lib/hooks/use-outfits";
import { usePairings } from "@/lib/hooks/use-pairings";
import { useOutfitTitle } from "@/lib/hooks/use-outfit-title";
import { useTypeLabel } from "@/lib/hooks/use-translated-constants";
import type { Outfit, OutfitItem } from "@/lib/types";
import { formatDate } from "@/lib/utils";

const PAGE_SIZE = 5;

interface UsageEntry {
  id: string;
  title: string;
  scheduledFor: string | null;
  items: OutfitItem[];
}

interface UsageListProps {
  label: string;
  entries: UsageEntry[];
  hasMore: boolean;
  loadingMore: boolean;
  onLoadMore: () => void;
}

function UsageList({
  label,
  entries,
  hasMore,
  loadingMore,
  onLoadMore,
}: UsageListProps) {
  const t = useTranslations("wardrobe.itemDetail.usage");
  const tc = useTranslations("common");
  const typeLabel = useTypeLabel();
  const locale = useLocale();
  const labelId = useId();

  return (
    <div className="space-y-1">
      <p id={labelId} className="text-xs text-muted-foreground">
        {label}
      </p>
      <ul aria-labelledby={labelId} className="space-y-0.5">
        {entries.map((entry) => (
          <li key={entry.id}>
            <Link
              href={`/dashboard/outfits/${entry.id}`}
              className="-mx-1.5 flex items-center gap-2 rounded-md px-1.5 py-1 text-xs transition-colors hover:bg-muted/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              <span className="flex shrink-0 -space-x-1" aria-hidden="true">
                {entry.items.slice(0, 3).map((item) => (
                  <span
                    key={item.id}
                    className="h-5 w-5 overflow-hidden rounded-full border-2 border-background bg-muted"
                  >
                    {item.thumbnail_url && (
                      <Image
                        src={item.thumbnail_url}
                        alt=""
                        width={20}
                        height={20}
                        className="h-full w-full object-cover"
                      />
                    )}
                  </span>
                ))}
              </span>
              <span className="min-w-0 flex-1 truncate font-medium">
                {entry.title}
              </span>
              <span className="whitespace-nowrap text-muted-foreground">
                {entry.scheduledFor
                  ? formatDate(entry.scheduledFor, locale)
                  : t("lookbook")}
              </span>
              <span className="sr-only">
                {entry.items
                  .map((item) => item.name || typeLabel(item.type))
                  .join(", ")}
              </span>
            </Link>
          </li>
        ))}
      </ul>
      {hasMore && (
        <Button
          variant="ghost"
          size="sm"
          className="h-7 px-2 text-xs"
          onClick={onLoadMore}
          disabled={loadingMore}
        >
          {tc("loadMore")}
        </Button>
      )}
    </div>
  );
}

export function ItemUsage({ itemId }: { itemId: string }) {
  const t = useTranslations("wardrobe.itemDetail.usage");
  const getTitle = useOutfitTitle();
  const outfits = useInfiniteOutfits(
    { item_id: itemId, is_pairing: false },
    PAGE_SIZE,
  );
  const pairings = usePairings(PAGE_SIZE, { itemId });

  const outfitPages = outfits.data?.pages ?? [];
  const pairingPages = pairings.data?.pages ?? [];
  const outfitTotal = outfitPages[0]?.total ?? 0;
  const pairingTotal = pairingPages[0]?.total ?? 0;

  const outfitEntries: UsageEntry[] = outfitPages
    .flatMap((page) => page.outfits)
    .map((outfit: Outfit) => ({
      id: outfit.id,
      title: getTitle(outfit),
      scheduledFor: outfit.scheduled_for,
      items: outfit.items,
    }));
  const pairingEntries: UsageEntry[] = pairingPages
    .flatMap((page) => page.pairings)
    .map((pairing) => ({
      id: pairing.id,
      title: getTitle({ ...pairing, name: null, replaces_outfit_id: null }),
      scheduledFor: pairing.scheduled_for,
      items: pairing.items,
    }));

  let body;
  if (outfits.isError || pairings.isError) {
    body = <p className="text-xs text-muted-foreground">{t("loadFailed")}</p>;
  } else if (outfits.isPending || pairings.isPending) {
    body = (
      <div className="space-y-1.5" aria-hidden="true">
        <div className="h-6 animate-pulse rounded-md bg-muted" />
        <div className="h-6 w-2/3 animate-pulse rounded-md bg-muted" />
      </div>
    );
  } else if (outfitTotal === 0 && pairingTotal === 0) {
    body = <p className="text-xs text-muted-foreground">{t("empty")}</p>;
  } else {
    body = (
      <div className="space-y-3">
        {outfitTotal > 0 && (
          <UsageList
            label={t("outfits", { count: outfitTotal })}
            entries={outfitEntries}
            hasMore={!!outfits.hasNextPage}
            loadingMore={outfits.isFetchingNextPage}
            onLoadMore={() => outfits.fetchNextPage()}
          />
        )}
        {pairingTotal > 0 && (
          <UsageList
            label={t("pairings", { count: pairingTotal })}
            entries={pairingEntries}
            hasMore={!!pairings.hasNextPage}
            loadingMore={pairings.isFetchingNextPage}
            onLoadMore={() => pairings.fetchNextPage()}
          />
        )}
      </div>
    );
  }

  return (
    <div className="space-y-2 border-t pt-2">
      <div className="flex items-center gap-2 text-sm font-medium">
        <Shirt className="h-4 w-4 text-muted-foreground" />
        {t("title")}
      </div>
      {body}
    </div>
  );
}
