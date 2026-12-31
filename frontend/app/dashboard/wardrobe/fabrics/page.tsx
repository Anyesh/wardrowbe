'use client';

import { useState } from 'react';
import Image from 'next/image';
import Link from 'next/link';
import { useTranslations } from 'next-intl';
import { toast } from 'sonner';
import { ArrowLeft, Check } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Skeleton } from '@/components/ui/skeleton';
import {
  ITEM_ROLE,
  MATERIAL_VALUES,
  MATERIAL_WEIGHTS,
  SLEEVE_VALUES,
  WEIGHT_VALUES,
} from '@/lib/generated/garment-vocabulary';
import { useAiUiEnabled } from '@/lib/hooks/use-features';
import { useItems, useUpdateItem } from '@/lib/hooks/use-items';
import {
  useMaterialLabel,
  useSleeveLabel,
  useTypeLabel,
  useWeightLabel,
} from '@/lib/hooks/use-translated-constants';
import type { TagChanges } from '@/lib/tag-edits';
import type { Item } from '@/lib/types';

// Radix Select cannot have an empty item value, so "no value" is this placeholder.
const NONE = '__none__';
const PAGE_SIZE = 24;
// Offered first because a wrong fabric on these spoils the most outfits.
const TYPE_CHIPS = ['pants', 'shirt', 'blazer', 'jacket', 'sweater', 't-shirt'];

interface ChoiceProps {
  label: string;
  values: readonly string[];
  value: string | null;
  labelFor: (value: string) => string;
  onChange: (value: string | null) => void;
}

function Choice({ label, values, value, labelFor, onChange }: ChoiceProps) {
  return (
    <div role="group" aria-label={label} className="space-y-1">
      <p className="text-xs text-muted-foreground">{label}</p>
      <div className="flex flex-wrap gap-1">
        {values.map((option) => (
          <Button
            key={option}
            type="button"
            size="sm"
            variant={value === option ? 'default' : 'outline'}
            aria-pressed={value === option}
            onClick={() => onChange(value === option ? null : option)}
          >
            {labelFor(option)}
          </Button>
        ))}
      </div>
    </div>
  );
}

interface FabricCardProps {
  item: Item;
  onSave: (id: string, tags: TagChanges) => Promise<void>;
  saving: boolean;
}

function FabricCard({ item, onSave, saving }: FabricCardProps) {
  const t = useTranslations('wardrobe.fabricReview');
  const typeLabel = useTypeLabel();
  const materialLabel = useMaterialLabel();
  const weightLabel = useWeightLabel();
  const sleeveLabel = useSleeveLabel();
  const [material, setMaterial] = useState(item.tags.material ?? null);
  const [weight, setWeight] = useState(item.tags.weight ?? null);
  const [sleeve, setSleeve] = useState(item.tags.sleeve ?? null);

  const name = item.name || typeLabel(item.type);
  const hasSleeves = ITEM_ROLE[item.type] !== 'bottom';
  // An older row can hold a material the list no longer offers; it stays visible.
  const materials: string[] =
    material && !(MATERIAL_VALUES as readonly string[]).includes(material)
      ? [...MATERIAL_VALUES, material]
      : [...MATERIAL_VALUES];

  const pickMaterial = (next: string) => {
    const value = next === NONE ? null : next;
    setMaterial(value);
    const usual = value ? MATERIAL_WEIGHTS[value] : undefined;
    // Naming the fiber of a knit says nothing about how thick it is, so its weight stays.
    if (usual && !(material === 'knit' && weight)) setWeight(usual);
  };

  const confirm = () =>
    onSave(item.id, {
      material,
      weight,
      ...(hasSleeves ? { sleeve } : {}),
      fabric_confirmed: true,
    });

  const photo = item.medium_url ?? item.thumbnail_url ?? item.image_url;

  return (
    <Card>
      <CardContent className="flex gap-4 p-4">
        <div className="relative h-44 w-32 shrink-0 overflow-hidden rounded-md bg-white">
          {photo && <Image src={photo} alt={name} fill sizes="128px" className="object-contain" />}
        </div>
        <div className="min-w-0 flex-1 space-y-3">
          <p className="truncate text-sm font-medium" title={name}>
            {name}
          </p>
          <Select value={material ?? NONE} onValueChange={pickMaterial}>
            <SelectTrigger aria-label={t('material')}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={NONE}>{t('none')}</SelectItem>
              {materials.map((value) => (
                <SelectItem key={value} value={value}>
                  {value === 'knit' ? t('knitFiberUnknown') : materialLabel(value)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Choice
            label={t('weight')}
            values={WEIGHT_VALUES}
            value={weight}
            labelFor={weightLabel}
            onChange={setWeight}
          />
          {hasSleeves && (
            <Choice
              label={t('sleeve')}
              values={SLEEVE_VALUES}
              value={sleeve}
              labelFor={sleeveLabel}
              onChange={setSleeve}
            />
          )}
          <Button size="sm" onClick={confirm} disabled={saving}>
            <Check className="mr-1.5 h-4 w-4" />
            {t('confirm')}
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

export default function FabricReviewPage() {
  const t = useTranslations('wardrobe.fabricReview');
  const tCommon = useTranslations('common');
  const typeLabel = useTypeLabel();
  const aiUiEnabled = useAiUiEnabled();
  const update = useUpdateItem();
  const [type, setType] = useState<string | undefined>();
  const [saving, setSaving] = useState<ReadonlySet<string>>(new Set());
  // Always the first page: a confirmed item leaves the list and the next ones move up.
  const { data, isLoading, isFetching, isError, refetch } = useItems(
    { fabric_confirmed: false, status: 'ready', type, sort_by: 'type', sort_order: 'asc' },
    1,
    PAGE_SIZE,
  );
  // Confirming updates the cached list at once. The card stays until the server has saved it, so
  // that a failed save leaves the person's corrections on screen.
  const items = (data?.items ?? []).filter(
    (item) => !item.tags.fabric_confirmed || saving.has(item.id),
  );
  // The next items are on their way when a whole page has just been confirmed.
  const loading = isLoading || (items.length === 0 && isFetching);

  const save = async (id: string, tags: TagChanges) => {
    setSaving((ids) => new Set(ids).add(id));
    try {
      await update.mutateAsync({ id, data: { tags } });
    } catch {
      toast.error(t('saveFailed'));
    } finally {
      setSaving((ids) => {
        const rest = new Set(ids);
        rest.delete(id);
        return rest;
      });
    }
  };

  return (
    <div className="space-y-6">
      <div className="space-y-1">
        <Button variant="ghost" size="sm" className="-ml-3" asChild>
          <Link href="/dashboard/wardrobe">
            <ArrowLeft className="mr-1.5 h-4 w-4" />
            {t('back')}
          </Link>
        </Button>
        <h1 className="text-2xl font-bold tracking-tight">{t('title')}</h1>
        <p className="text-sm text-muted-foreground">{t(aiUiEnabled ? 'description' : 'descriptionManual')}</p>
        {data && data.total > 0 && (
          <p className="text-sm font-medium">{t('remaining', { count: data.total })}</p>
        )}
      </div>

      <div className="flex flex-wrap gap-2">
        {[undefined, ...TYPE_CHIPS].map((value) => (
          <Button
            key={value ?? 'all'}
            size="sm"
            variant={type === value ? 'default' : 'outline'}
            aria-pressed={type === value}
            onClick={() => setType(value)}
          >
            {value ? typeLabel(value) : t('all')}
          </Button>
        ))}
      </div>

      {loading ? (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
          {Array.from({ length: 6 }, (_, i) => (
            <Skeleton key={i} className="h-56" />
          ))}
        </div>
      ) : items.length === 0 ? (
        isError ? (
          <div className="space-y-3 py-12 text-center">
            <p className="text-muted-foreground">{t('loadFailed')}</p>
            <Button variant="outline" size="sm" onClick={() => refetch()}>
              {tCommon('retry')}
            </Button>
          </div>
        ) : (
          <p className="py-12 text-center text-muted-foreground">
            {type ? t('doneForType', { type: typeLabel(type) }) : t('done')}
          </p>
        )
      ) : (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
          {items.map((item) => (
            <FabricCard key={item.id} item={item} onSave={save} saving={saving.has(item.id)} />
          ))}
        </div>
      )}
    </div>
  );
}
