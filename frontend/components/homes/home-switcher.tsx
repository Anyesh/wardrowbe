'use client';

import { Check, House } from 'lucide-react';
import { useTranslations } from 'next-intl';
import { toast } from 'sonner';
import { Button } from '@/components/ui/button';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { useDescribeError } from '@/lib/errors';
import { useHomeName, useHomes, useSelectHome } from '@/lib/hooks/use-homes';

/** Chooses the home that suggestions and the weather use. Not shown to someone with one home. */
export function HomeSwitcher() {
  const t = useTranslations('homes');
  const { data: homes } = useHomes();
  const selectHome = useSelectHome();
  const homeName = useHomeName();
  const describeError = useDescribeError();

  if (!homes || homes.length < 2) return null;
  const current = homes.find((home) => home.is_current) ?? homes[0];

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="outline"
          size="sm"
          className="max-w-[9rem] gap-2 sm:max-w-[14rem]"
          disabled={selectHome.isPending}
          aria-label={t('switcher', { name: homeName(current) })}
        >
          <House className="h-4 w-4 shrink-0" aria-hidden="true" />
          <span className="truncate">{homeName(current)}</span>
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {homes.map((home) => (
          <DropdownMenuItem
            key={home.id}
            className="flex items-center justify-between gap-3"
            onClick={() => {
              if (home.id === current.id) return;
              selectHome.mutate(home.id, {
                onError: (error) => toast.error(describeError(error, t('saveError'))),
              });
            }}
          >
            <span>{homeName(home)}</span>
            {home.id === current.id && <Check className="h-4 w-4 shrink-0" aria-hidden="true" />}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
