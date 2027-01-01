'use client';

import { useState } from 'react';
import { Loader2 } from 'lucide-react';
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
import { Label } from '@/components/ui/label';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { useDescribeError } from '@/lib/errors';
import { useHomeName, useHomes, useMoveItems } from '@/lib/hooks/use-homes';
import type { BulkOperationParams } from '@/lib/hooks/use-items';

const NO_CLOSET = 'none';

interface MoveItemsDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  selection: BulkOperationParams;
  count: number;
  // Where a single item is now, so that the dialog opens on it.
  from?: { homeId?: string | null; closetId?: string | null };
  onMoved?: () => void;
}

export function MoveItemsDialog({ open, onOpenChange, ...form }: MoveItemsDialogProps) {
  const t = useTranslations('homes');
  const tc = useTranslations('common');

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{t('moveTitle')}</DialogTitle>
          <DialogDescription>{tc('selected', { count: form.count })}</DialogDescription>
        </DialogHeader>
        {/* Mounted only while open, so the choice starts afresh each time. */}
        <MoveItemsForm {...form} onDone={() => onOpenChange(false)} />
      </DialogContent>
    </Dialog>
  );
}

function MoveItemsForm({
  selection,
  from,
  onMoved,
  onDone,
}: Omit<MoveItemsDialogProps, 'open' | 'onOpenChange'> & { onDone: () => void }) {
  const t = useTranslations('homes');
  const tc = useTranslations('common');
  const { data: homes = [] } = useHomes();
  const homeName = useHomeName();
  const moveItems = useMoveItems();
  const describeError = useDescribeError();
  const [chosenHomeId, setChosenHomeId] = useState(from?.homeId ?? null);
  const [closetId, setClosetId] = useState(from?.closetId ?? NO_CLOSET);

  const home =
    homes.find((h) => h.id === chosenHomeId) ?? homes.find((h) => h.is_current) ?? homes[0];

  const handleMove = async () => {
    try {
      const result = await moveItems.mutateAsync({
        ...selection,
        home_id: home.id,
        closet_id: closetId === NO_CLOSET ? null : closetId,
      });
      toast.success(t('moved', { count: result.moved }));
      onMoved?.();
      onDone();
    } catch (error) {
      toast.error(describeError(error, t('moveError')));
    }
  };

  if (!home) return null;

  return (
    <div className="space-y-4">
      <div className="space-y-2">
        <Label htmlFor="move-home">{t('home')}</Label>
        <Select
          value={home.id}
          onValueChange={(value) => {
            setChosenHomeId(value);
            setClosetId(NO_CLOSET);
          }}
        >
          <SelectTrigger id="move-home">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {homes.map((h) => (
              <SelectItem key={h.id} value={h.id}>
                {homeName(h)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      {home.closets.length > 0 && (
        <div className="space-y-2">
          <Label htmlFor="move-closet">{t('closet')}</Label>
          <Select value={closetId} onValueChange={setClosetId}>
            <SelectTrigger id="move-closet">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value={NO_CLOSET}>{t('noCloset')}</SelectItem>
              {home.closets.map((closet) => (
                <SelectItem key={closet.id} value={closet.id}>
                  {closet.name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      )}
      <div className="flex justify-end gap-2">
        <Button variant="outline" onClick={onDone}>
          {tc('cancel')}
        </Button>
        <Button onClick={handleMove} disabled={moveItems.isPending}>
          {moveItems.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
          {t('move')}
        </Button>
      </div>
    </div>
  );
}
