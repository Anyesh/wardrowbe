import { Shirt } from 'lucide-react';
import type { GraphItem } from '@/lib/hooks/use-graph';

export function GraphItemThumb({ item, label }: { item: GraphItem; label: string }) {
  return (
    <div className="h-20 w-20 shrink-0 overflow-hidden rounded-md bg-muted" title={label}>
      {item.thumbnail_url ? (
        // eslint-disable-next-line @next/next/no-img-element
        <img src={item.thumbnail_url} alt={label} className="h-full w-full object-cover" />
      ) : (
        <div className="flex h-full w-full items-center justify-center">
          <Shirt className="h-6 w-6 text-muted-foreground" aria-hidden="true" />
        </div>
      )}
    </div>
  );
}
