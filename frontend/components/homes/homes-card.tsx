'use client';

import { useState } from 'react';
import { Check, House, Loader2, Pencil, Plus, Trash2, X } from 'lucide-react';
import { useTranslations } from 'next-intl';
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
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { useDescribeError } from '@/lib/errors';
import {
  useCreateCloset,
  useCreateHome,
  useDeleteCloset,
  useDeleteHome,
  useHomeName,
  useHomes,
  useRenameCloset,
  useSelectHome,
  useUpdateHome,
  type Closet,
  type Home,
  type HomeInput,
} from '@/lib/hooks/use-homes';
import { useUserTimezone } from '@/lib/hooks/use-user';
import { LOCATION_NAME_MAX_LENGTH } from '@/lib/location';

const NAME_MAX_LENGTH = 100;

// The server accepts any IANA zone, and a second home is often in one that a short list lacks.
function timezoneOptions(selected: string): string[] {
  return Array.from(new Set(['UTC', selected, ...Intl.supportedValuesOf('timeZone')])).sort();
}

function useSaveErrorToast() {
  const t = useTranslations('homes');
  const describeError = useDescribeError();
  return (error: unknown) => toast.error(describeError(error, t('saveError')));
}

export function HomesCard() {
  const t = useTranslations('homes');
  const { data: homes } = useHomes();
  const createHome = useCreateHome();
  const onError = useSaveErrorToast();
  const [adding, setAdding] = useState(false);

  if (!homes?.length) return null;

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <House className="h-5 w-5" />
          {t('title')}
        </CardTitle>
        <CardDescription>{t('description')}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <ul className="divide-y rounded-lg border">
          {homes.map((home) => (
            <HomeRow key={home.id} home={home} homes={homes} />
          ))}
        </ul>
        {adding ? (
          <HomeForm
            pending={createHome.isPending}
            onCancel={() => setAdding(false)}
            onSubmit={(data) =>
              createHome.mutate(data, { onSuccess: () => setAdding(false), onError })
            }
          />
        ) : (
          <Button variant="outline" onClick={() => setAdding(true)}>
            <Plus className="mr-2 h-4 w-4" />
            {t('add')}
          </Button>
        )}
      </CardContent>
    </Card>
  );
}

function HomeRow({ home, homes }: { home: Home; homes: Home[] }) {
  const t = useTranslations('homes');
  const tc = useTranslations('common');
  const homeName = useHomeName();
  const selectHome = useSelectHome();
  const updateHome = useUpdateHome();
  const onError = useSaveErrorToast();
  const [editing, setEditing] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const name = homeName(home);
  const several = homes.length > 1;

  return (
    <li className="space-y-3 p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="flex flex-wrap items-center gap-2 font-medium">
            <span className="break-words">{name}</span>
            {several && home.is_current && <Badge variant="secondary">{t('current')}</Badge>}
          </p>
          <p className="text-sm text-muted-foreground">
            {[home.location_name, home.timezone, tc('itemCount', { count: home.item_count })]
              .filter(Boolean)
              .join(' · ')}
          </p>
        </div>
        <div className="flex items-center gap-1">
          {several && !home.is_current && (
            <Button
              variant="outline"
              size="sm"
              disabled={selectHome.isPending}
              onClick={() => selectHome.mutate(home.id, { onError })}
            >
              {t('use')}
            </Button>
          )}
          <Button
            variant="ghost"
            size="icon"
            className="h-9 w-9"
            aria-label={t('edit', { name })}
            onClick={() => setEditing(!editing)}
          >
            <Pencil className="h-4 w-4" />
          </Button>
          {several && (
            <Button
              variant="ghost"
              size="icon"
              className="h-9 w-9"
              aria-label={t('delete', { name })}
              onClick={() => setConfirmingDelete(true)}
            >
              <Trash2 className="h-4 w-4" />
            </Button>
          )}
        </div>
      </div>

      {editing && (
        <HomeForm
          home={home}
          pending={updateHome.isPending}
          onCancel={() => setEditing(false)}
          onSubmit={(data) =>
            updateHome.mutate(
              { id: home.id, ...data },
              { onSuccess: () => setEditing(false), onError }
            )
          }
        />
      )}

      <Closets home={home} />

      {confirmingDelete && (
        <DeleteHomeDialog home={home} homes={homes} onClose={() => setConfirmingDelete(false)} />
      )}
    </li>
  );
}

function HomeForm({
  home,
  pending,
  onSubmit,
  onCancel,
}: {
  home?: Home;
  pending: boolean;
  onSubmit: (data: HomeInput) => void;
  onCancel: () => void;
}) {
  const t = useTranslations('homes');
  const tc = useTranslations('common');
  const homeName = useHomeName();
  const userTimezone = useUserTimezone();
  const fieldId = home?.id ?? 'new';
  const [name, setName] = useState(home ? homeName(home) : '');
  const [city, setCity] = useState(home?.location_name ?? '');
  const [timezone, setTimezone] = useState(home?.timezone ?? userTimezone);

  const handleSubmit = (event: React.FormEvent) => {
    event.preventDefault();
    const data: HomeInput = { timezone };
    if (!home || name.trim() !== homeName(home)) data.name = name.trim();
    if (city.trim() !== (home?.location_name ?? '')) {
      data.location_name = city.trim() || null;
      // The saved coordinates belong to the old city. Without them the weather goes by the name.
      data.location_lat = null;
      data.location_lon = null;
    }
    onSubmit(data);
  };

  return (
    <form onSubmit={handleSubmit} className="space-y-4 rounded-lg border bg-muted/30 p-4">
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="space-y-2">
          <Label htmlFor={`home-name-${fieldId}`}>{t('name')}</Label>
          <Input
            id={`home-name-${fieldId}`}
            value={name}
            maxLength={NAME_MAX_LENGTH}
            onChange={(e) => setName(e.target.value)}
            placeholder={t('namePlaceholder')}
          />
        </div>
        <div className="space-y-2">
          <Label htmlFor={`home-timezone-${fieldId}`}>{t('timezone')}</Label>
          <Select value={timezone} onValueChange={setTimezone}>
            <SelectTrigger id={`home-timezone-${fieldId}`}>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {timezoneOptions(timezone).map((zone) => (
                <SelectItem key={zone} value={zone}>
                  {zone}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>
      <div className="space-y-2">
        <Label htmlFor={`home-city-${fieldId}`}>{t('city')}</Label>
        <Input
          id={`home-city-${fieldId}`}
          value={city}
          maxLength={LOCATION_NAME_MAX_LENGTH}
          onChange={(e) => setCity(e.target.value)}
        />
        <p className="text-xs text-muted-foreground">{t('cityHint')}</p>
      </div>
      <div className="flex justify-end gap-2">
        <Button type="button" variant="outline" onClick={onCancel}>
          {tc('cancel')}
        </Button>
        <Button type="submit" disabled={!name.trim() || pending}>
          {pending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
          {tc('save')}
        </Button>
      </div>
    </form>
  );
}

function Closets({ home }: { home: Home }) {
  const t = useTranslations('homes');
  const createCloset = useCreateCloset();
  const renameCloset = useRenameCloset();
  const deleteCloset = useDeleteCloset();
  const onError = useSaveErrorToast();
  const [adding, setAdding] = useState(false);
  const [renaming, setRenaming] = useState<Closet | null>(null);

  return (
    <div className="flex flex-wrap items-center gap-2" role="group" aria-label={t('closets')}>
      {home.closets.map((closet) =>
        renaming?.id === closet.id ? (
          <ClosetNameForm
            key={closet.id}
            initial={closet.name}
            pending={renameCloset.isPending}
            onCancel={() => setRenaming(null)}
            onSubmit={(name) =>
              renameCloset.mutate(
                { homeId: home.id, closetId: closet.id, name },
                { onSuccess: () => setRenaming(null), onError }
              )
            }
          />
        ) : (
          <Badge key={closet.id} variant="outline" className="gap-1 py-1 pr-1 font-normal">
            <button
              type="button"
              className="hover:underline"
              aria-label={t('edit', { name: closet.name })}
              onClick={() => setRenaming(closet)}
            >
              {closet.name}
            </button>
            <span className="text-muted-foreground">{closet.item_count}</span>
            <button
              type="button"
              className="rounded-full p-1 text-muted-foreground hover:text-foreground"
              aria-label={t('delete', { name: closet.name })}
              disabled={deleteCloset.isPending}
              onClick={() =>
                deleteCloset.mutate({ homeId: home.id, closetId: closet.id }, { onError })
              }
            >
              <X className="h-3 w-3" />
            </button>
          </Badge>
        )
      )}
      {adding ? (
        <ClosetNameForm
          pending={createCloset.isPending}
          onCancel={() => setAdding(false)}
          onSubmit={(name) =>
            createCloset.mutate(
              { homeId: home.id, name },
              { onSuccess: () => setAdding(false), onError }
            )
          }
        />
      ) : (
        <Button variant="ghost" size="sm" className="h-8 text-xs" onClick={() => setAdding(true)}>
          <Plus className="mr-1 h-3 w-3" />
          {t('addCloset')}
        </Button>
      )}
    </div>
  );
}

function ClosetNameForm({
  initial = '',
  pending,
  onSubmit,
  onCancel,
}: {
  initial?: string;
  pending: boolean;
  onSubmit: (name: string) => void;
  onCancel: () => void;
}) {
  const t = useTranslations('homes');
  const tc = useTranslations('common');
  const [name, setName] = useState(initial);

  return (
    <form
      className="flex items-center gap-1"
      onSubmit={(event) => {
        event.preventDefault();
        if (name.trim()) onSubmit(name.trim());
      }}
    >
      <Input
        autoFocus
        className="h-8 w-44 text-sm"
        value={name}
        maxLength={NAME_MAX_LENGTH}
        aria-label={t('closet')}
        placeholder={t('closetPlaceholder')}
        onChange={(e) => setName(e.target.value)}
        onKeyDown={(e) => e.key === 'Escape' && onCancel()}
      />
      <Button
        type="submit"
        size="icon"
        className="h-8 w-8"
        disabled={!name.trim() || pending}
        aria-label={tc('save')}
      >
        <Check className="h-4 w-4" />
      </Button>
      <Button
        type="button"
        variant="ghost"
        size="icon"
        className="h-8 w-8"
        onClick={onCancel}
        aria-label={tc('cancel')}
      >
        <X className="h-4 w-4" />
      </Button>
    </form>
  );
}

function DeleteHomeDialog({
  home,
  homes,
  onClose,
}: {
  home: Home;
  homes: Home[];
  onClose: () => void;
}) {
  const t = useTranslations('homes');
  const tc = useTranslations('common');
  const homeName = useHomeName();
  const deleteHome = useDeleteHome();
  const onError = useSaveErrorToast();
  const others = homes.filter((h) => h.id !== home.id);
  const [targetId, setTargetId] = useState((others.find((h) => h.is_current) ?? others[0]).id);

  return (
    <AlertDialog open onOpenChange={(open) => !open && onClose()}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t('deleteTitle', { name: homeName(home) })}</AlertDialogTitle>
          <AlertDialogDescription>{t('deleteDescription')}</AlertDialogDescription>
        </AlertDialogHeader>
        <div className="space-y-2">
          <Label htmlFor="delete-home-target">{t('moveTo')}</Label>
          <Select value={targetId} onValueChange={setTargetId}>
            <SelectTrigger id="delete-home-target">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {others.map((h) => (
                <SelectItem key={h.id} value={h.id}>
                  {homeName(h)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <AlertDialogFooter>
          <AlertDialogCancel>{tc('cancel')}</AlertDialogCancel>
          <AlertDialogAction
            className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
            onClick={() => deleteHome.mutate({ id: home.id, moveItemsTo: targetId }, { onError })}
          >
            {tc('delete')}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
