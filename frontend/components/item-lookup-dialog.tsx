'use client';

import { useEffect, useState } from 'react';
import { ArrowLeft, ExternalLink, Loader2, Search } from 'lucide-react';
import { useTranslations } from 'next-intl';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Textarea } from '@/components/ui/textarea';
import { parsePrice } from '@/lib/currency';
import { useDescribeError } from '@/lib/errors';
import { MATERIAL_VALUES } from '@/lib/generated/garment-vocabulary';
import {
  useApplyLookup,
  useItemLookup,
  useLookupDetails,
  type LookupCandidate,
  type LookupDetails,
  type LookupEdits,
} from '@/lib/hooks/use-item-lookup';
import { useClothingColors, useMaterialLabel } from '@/lib/hooks/use-translated-constants';
import { primaryColorOfItem } from '@/lib/tag-edits';
import type { Item } from '@/lib/types';
import { cn } from '@/lib/utils';

const NONE = 'none';
const MAX_QUERY_LENGTH = 200;

interface ItemLookupDialogProps {
  item: Item;
  onClose: () => void;
}

export function ItemLookupDialog({ item, onClose }: ItemLookupDialogProps) {
  const t = useTranslations('itemLookup');
  const describeError = useDescribeError();
  const search = useItemLookup(item.id);
  const readDetails = useLookupDetails(item.id);
  const [query, setQuery] = useState('');
  const [picked, setPicked] = useState<{
    candidate: LookupCandidate;
    details: LookupDetails;
  } | null>(null);

  const runSearch = async (words?: string) => {
    try {
      const result = await search.mutateAsync(words);
      setQuery(result.query);
    } catch (error) {
      toast.error(describeError(error, t('searchError')));
    }
  };

  useEffect(() => {
    void runSearch();
    // Only once, with the item's own words. After that the person searches.
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const pick = async (candidate: LookupCandidate) => {
    let details: LookupDetails = { page_read: false, image_urls: [] };
    try {
      details = await readDetails.mutateAsync(candidate.url);
    } catch (error) {
      // The search result alone is still worth reviewing.
      console.warn('Could not read the product page', error);
    }
    setPicked({ candidate, details });
  };

  const candidates = search.data?.candidates;

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{picked ? t('reviewTitle') : t('title')}</DialogTitle>
          <DialogDescription>
            {picked ? t('reviewDescription') : t('description')}
          </DialogDescription>
        </DialogHeader>
        {picked ? (
          <ReviewForm
            item={item}
            candidate={picked.candidate}
            details={picked.details}
            onBack={() => setPicked(null)}
            onSaved={onClose}
          />
        ) : (
          <div className="space-y-4">
            <form
              className="flex gap-2"
              onSubmit={(event) => {
                event.preventDefault();
                if (query.trim()) void runSearch(query.trim());
              }}
            >
              <Input
                value={query}
                maxLength={MAX_QUERY_LENGTH}
                aria-label={t('searchLabel')}
                placeholder={t('searchPlaceholder')}
                onChange={(event) => setQuery(event.target.value)}
              />
              <Button type="submit" disabled={!query.trim() || search.isPending}>
                {search.isPending ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Search className="h-4 w-4" />
                )}
                <span className="ml-2">{t('search')}</span>
              </Button>
            </form>
            {candidates?.length === 0 && !search.isPending && (
              <p className="py-8 text-center text-sm text-muted-foreground">
                {search.data?.query ? t('noResults') : t('nothingToSearch')}
              </p>
            )}
            {!!candidates?.length && (
              <ul className="grid grid-cols-2 gap-3 sm:grid-cols-3" aria-busy={readDetails.isPending}>
                {candidates.map((candidate) => (
                  <li key={candidate.image_url}>
                    <button
                      type="button"
                      disabled={readDetails.isPending}
                      onClick={() => pick(candidate)}
                      className="flex h-full w-full flex-col overflow-hidden rounded-lg border text-left hover:border-primary disabled:opacity-60"
                    >
                      <RemotePhoto src={candidate.thumbnail_url} />
                      <span className="space-y-0.5 p-2 text-xs">
                        <span className="line-clamp-2 font-medium">{candidate.title}</span>
                        <span className="block truncate text-muted-foreground">
                          {candidate.site}
                        </span>
                      </span>
                      {readDetails.isPending && readDetails.variables === candidate.url && (
                        <span className="flex items-center gap-1 p-2 pt-0 text-xs text-muted-foreground">
                          <Loader2 className="h-3 w-3 animate-spin" />
                          {t('reading')}
                        </span>
                      )}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

// A picture on someone else's site: a plain img, so that it is neither proxied nor cached by this
// server, and no referrer, so that the site does not learn where it is shown.
function RemotePhoto({ src }: { src: string }) {
  return (
    // eslint-disable-next-line @next/next/no-img-element
    <img
      src={src}
      alt=""
      loading="lazy"
      referrerPolicy="no-referrer"
      className="aspect-square w-full bg-white object-contain"
    />
  );
}

function ReviewForm({
  item,
  candidate,
  details,
  onBack,
  onSaved,
}: {
  item: Item;
  candidate: LookupCandidate;
  details: LookupDetails;
  onBack: () => void;
  onSaved: () => void;
}) {
  const t = useTranslations('itemLookup');
  const ti = useTranslations('wardrobe.itemDetail');
  const tc = useTranslations('common');
  const describeError = useDescribeError();
  const apply = useApplyLookup(item.id);
  const colors = useClothingColors();
  const materialLabel = useMaterialLabel();

  const now = {
    name: item.name ?? '',
    brand: item.brand ?? '',
    primary_color: primaryColorOfItem(item) ?? '',
    material: item.tags?.material ?? '',
    purchase_price: item.purchase_price ?? '',
    notes: item.notes ?? '',
  };
  const found = {
    name: details.name || candidate.title.slice(0, 100),
    brand: details.brand ?? '',
    primary_color: details.color ?? '',
    material: details.material ?? '',
    notes: details.description ?? '',
  };
  // What the item already says is kept unless the person takes over what was found. The price is
  // never filled in: what the shop asks is not what was paid.
  const [form, setForm] = useState({
    name: now.name || found.name,
    brand: now.brand || found.brand,
    primary_color: now.primary_color || found.primary_color,
    material: now.material || found.material,
    purchase_price: now.purchase_price,
    notes: now.notes,
  });
  const photos = Array.from(new Set([candidate.image_url, ...details.image_urls])).slice(0, 6);
  const [photo, setPhoto] = useState<string | null>(photos[0]);
  const [keepLink, setKeepLink] = useState(true);

  type FieldName = keyof typeof form;
  const set = (field: FieldName) => (value: string) =>
    setForm((current) => ({ ...current, [field]: value }));

  const offerFound = (field: keyof typeof found, label?: string) =>
    found[field] && found[field] !== form[field] ? (
      <button
        type="button"
        className="line-clamp-2 text-left text-xs text-primary hover:underline"
        onClick={() => set(field)(found[field])}
      >
        {t('useFound', { value: label ?? found[field] })}
      </button>
    ) : null;

  const colorName = (value: string) => colors.find((c) => c.value === value)?.name ?? value;
  const colorValues = colors.map((c) => c.value as string);
  const materialValues: string[] = [...MATERIAL_VALUES];

  const handleSave = async () => {
    const price = parsePrice(form.purchase_price);
    if (price === undefined) {
      toast.error(ti('invalidPrice'));
      return;
    }
    const edits: LookupEdits = { tags: {} };
    for (const field of ['name', 'brand', 'primary_color', 'notes'] as const) {
      const value = form[field].trim();
      if (value !== now[field]) edits[field] = value || null;
    }
    if (price !== (now.purchase_price || null)) edits.purchase_price = price;
    if (form.material !== now.material) edits.tags.material = form.material || null;
    if (keepLink) edits.tags.source_url = candidate.url;
    try {
      await apply.mutateAsync({ image_url: photo, item: edits });
      toast.success(t('saved'));
      onSaved();
    } catch (error) {
      toast.error(describeError(error, t('saveError')));
    }
  };

  return (
    <form
      className="space-y-5"
      onSubmit={(event) => {
        event.preventDefault();
        void handleSave();
      }}
    >
      {!details.page_read && (
        <p className="rounded-md bg-muted p-3 text-sm text-muted-foreground">{t('pageNotRead')}</p>
      )}

      <fieldset className="space-y-2">
        <legend className="text-sm font-medium">{t('photo')}</legend>
        <div className="grid grid-cols-3 gap-2 sm:grid-cols-4">
          {[null, ...photos].map((url, index) => (
            <button
              key={url ?? 'mine'}
              type="button"
              aria-pressed={photo === url}
              aria-label={url ? t('photoOption', { number: index }) : t('keepMine')}
              onClick={() => setPhoto(url)}
              className={cn(
                'overflow-hidden rounded-lg border-2',
                photo === url ? 'border-primary' : 'border-transparent'
              )}
            >
              <RemotePhoto src={url ?? item.thumbnail_url ?? item.image_url ?? ''} />
              {!url && <span className="block p-1 text-xs">{t('keepMine')}</span>}
            </button>
          ))}
        </div>
        <p className="text-xs text-muted-foreground">{t('photoHint')}</p>
      </fieldset>

      <div className="grid gap-4 sm:grid-cols-2">
        <Field id="lookup-name" label={ti('name')} found={offerFound('name')}>
          <Input
            id="lookup-name"
            maxLength={100}
            value={form.name}
            onChange={(e) => set('name')(e.target.value)}
          />
        </Field>
        <Field id="lookup-brand" label={ti('brand')} found={offerFound('brand')}>
          <Input
            id="lookup-brand"
            maxLength={100}
            value={form.brand}
            onChange={(e) => set('brand')(e.target.value)}
          />
        </Field>
        <Field
          id="lookup-color"
          label={ti('primaryColor')}
          found={offerFound('primary_color', colorName(found.primary_color))}
        >
          <Choice
            id="lookup-color"
            value={form.primary_color}
            values={colorValues}
            labelOf={colorName}
            none={ti('tagsEditor.none')}
            onChange={set('primary_color')}
          />
        </Field>
        <Field
          id="lookup-material"
          label={ti('tagsEditor.material')}
          found={offerFound('material', found.material && materialLabel(found.material))}
        >
          <Choice
            id="lookup-material"
            value={form.material}
            values={materialValues}
            labelOf={materialLabel}
            none={ti('tagsEditor.none')}
            onChange={set('material')}
          />
        </Field>
        <Field id="lookup-price" label={ti('purchasePrice')}>
          <Input
            id="lookup-price"
            inputMode="decimal"
            value={form.purchase_price}
            onChange={(e) => set('purchase_price')(e.target.value)}
          />
          {details.price && (
            <p className="text-xs text-muted-foreground">
              {t('shopPrice', { price: [details.price, details.currency].filter(Boolean).join(' ') })}
            </p>
          )}
        </Field>
      </div>
      <Field id="lookup-notes" label={ti('notes')} found={offerFound('notes')}>
        <Textarea
          id="lookup-notes"
          rows={3}
          value={form.notes}
          onChange={(e) => set('notes')(e.target.value)}
        />
      </Field>

      <label className="flex items-start gap-2 text-sm">
        <input
          type="checkbox"
          className="mt-1"
          checked={keepLink}
          onChange={(e) => setKeepLink(e.target.checked)}
        />
        <span className="min-w-0">
          {t('keepLink')}{' '}
          <a
            href={candidate.url}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 text-primary hover:underline"
          >
            {candidate.site}
            <ExternalLink className="h-3 w-3" />
          </a>
        </span>
      </label>

      <div className="flex justify-between gap-2">
        <Button type="button" variant="ghost" onClick={onBack}>
          <ArrowLeft className="mr-2 h-4 w-4" />
          {t('back')}
        </Button>
        <Button type="submit" disabled={apply.isPending}>
          {apply.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
          {tc('save')}
        </Button>
      </div>
    </form>
  );
}

function Field({
  id,
  label,
  found,
  children,
}: {
  id: string;
  label: string;
  found?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>{label}</Label>
      {children}
      {found}
    </div>
  );
}

function Choice({
  id,
  value,
  values,
  labelOf,
  none,
  onChange,
}: {
  id: string;
  value: string;
  values: string[];
  labelOf: (value: string) => string;
  none: string;
  onChange: (value: string) => void;
}) {
  // An older item can hold a value that is no longer in the list.
  const options = value && !values.includes(value) ? [value, ...values] : values;
  return (
    <Select value={value || NONE} onValueChange={(next) => onChange(next === NONE ? '' : next)}>
      <SelectTrigger id={id}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={NONE}>{none}</SelectItem>
        {options.map((option) => (
          <SelectItem key={option} value={option}>
            {labelOf(option)}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
