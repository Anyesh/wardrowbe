'use client';

import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from 'react';
import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { useTranslations } from 'next-intl';
import { AlertCircle, AlertTriangle, Loader2 } from 'lucide-react';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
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
import { CanvasPanel } from '@/components/studio/canvas-panel';
import { DetailsPanel } from '@/components/studio/details-panel';
import { PhotoPanel, type PhotoPin } from '@/components/studio/photo-panel';
import { ItemPicker } from '@/components/shared/item-picker';
import { CloneToLookbookDialog } from '@/components/shared/clone-to-lookbook-dialog';
import { ApiError } from '@/lib/api';
import { useDescribeError } from '@/lib/errors';
import { useItems } from '@/lib/hooks/use-items';
import { useOutfit } from '@/lib/hooks/use-outfits';
import {
  useCreateStudioOutfit,
  usePatchOutfit,
  useRemoveOutfitPhoto,
  useSetOutfitPhoto,
} from '@/lib/hooks/use-studio';
import { useBoardBackgroundRemoval } from '@/lib/studio/use-board-background-removal';
import { useUserToday } from '@/lib/hooks/use-user';
import { useTypeLabel } from '@/lib/hooks/use-translated-constants';
import {
  INITIAL_STUDIO_STATE,
  studioReducer,
  type BoardPoint,
  type StudioItem,
} from '@/lib/studio/editor-state';
import { layoutFromOutfitItems, sanitizeLayout } from '@/lib/studio/board-layout';
import { normalizeSeasons, seasonsToSend } from '@/lib/studio/seasons';
import {
  clearDraft,
  loadDraft,
  saveDraft,
  type StudioDraft,
} from '@/lib/studio/draft-storage';
import type { Item } from '@/lib/types';
import { isWornImmutableError } from '@/lib/studio/errors';
import { computeEditLoadPhase } from '@/lib/studio/edit-load';

// Below the grid's lg breakpoint the photo and the wardrobe are stacked, a screen or more apart.
function scrollToWhenStacked(section: HTMLElement | null) {
  if (window.matchMedia('(min-width: 1024px)').matches) return;
  section?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

export default function StudioEditorPage() {
  const t = useTranslations('outfits');
  const tc = useTranslations('common');
  const describeError = useDescribeError();
  const typeLabel = useTypeLabel();
  const router = useRouter();
  const searchParams = useSearchParams();
  const editId = searchParams.get('edit') || undefined;
  const isEditMode = !!editId;

  const [state, dispatch] = useReducer(studioReducer, INITIAL_STUDIO_STATE);
  const backgroundRemoval = useBoardBackgroundRemoval(
    (item) => dispatch({ type: 'UPDATE_PHOTO', item }),
    (itemId) => dispatch({ type: 'REMOVE_ITEM', itemId })
  );
  const loadedSeasons = useRef<string[]>([]);
  const [draftPrompted, setDraftPrompted] = useState(false);
  const [pendingDraft, setPendingDraft] = useState<StudioDraft | null>(null);
  const [editLoaded, setEditLoaded] = useState(false);
  const [wornConflictOpen, setWornConflictOpen] = useState(false);
  const [cloneDialogOpen, setCloneDialogOpen] = useState(false);

  // The outfit's photo: one just chosen is uploaded once the outfit is saved.
  const [photoFile, setPhotoFile] = useState<File | null>(null);
  const [photoPreview, setPhotoPreview] = useState<string | null>(null);
  const [photoRemoved, setPhotoRemoved] = useState(false);
  const [photoPoint, setPhotoPoint] = useState<BoardPoint | null>(null);
  const photoSection = useRef<HTMLDivElement>(null);
  const wardrobeSection = useRef<HTMLDivElement>(null);
  const [photoPins, setPhotoPins] = useState<Record<string, BoardPoint>>({});

  const createMutation = useCreateStudioOutfit();
  const patchMutation = usePatchOutfit();
  const setPhotoMutation = useSetOutfitPhoto();
  const removePhotoMutation = useRemoveOutfitPhoto();

  useEffect(() => {
    if (!photoFile) {
      setPhotoPreview(null);
      return;
    }
    const url = URL.createObjectURL(photoFile);
    setPhotoPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [photoFile]);
  const getUserToday = useUserToday();

  const {
    data: editOutfit,
    isLoading: editLoading,
    isError: editIsError,
    error: editError,
    refetch: refetchEdit,
  } = useOutfit(editId);

  const editErrorStatus =
    editError instanceof ApiError ? editError.status : null;
  const editOutfitIsWorn = !!editOutfit?.feedback?.worn_at;

  useEffect(() => {
    if (!isEditMode || editLoaded || !editOutfit) return;
    if (editOutfit.feedback?.worn_at) return;
    const items: StudioItem[] = editOutfit.items.map((item) => ({
      id: item.id,
      type: item.type,
      name: item.name ?? null,
      thumbnail_url: item.thumbnail_url ?? null,
      image_url: item.image_url ?? null,
      medium_url: item.medium_url ?? null,
      primary_color: item.primary_color ?? null,
    }));
    loadedSeasons.current = editOutfit.seasons ?? [];
    dispatch({
      type: 'LOAD',
      state: {
        items,
        layout: layoutFromOutfitItems(editOutfit.items),
        name: editOutfit.name ?? '',
        occasion: editOutfit.occasion ?? null,
        seasons: normalizeSeasons(loadedSeasons.current),
      },
    });
    setEditLoaded(true);
    setDraftPrompted(true);
  }, [editOutfit, editLoaded, isEditMode]);

  useEffect(() => {
    if (isEditMode || draftPrompted) return;
    const draft = loadDraft();
    if (draft && draft.items.length > 0) {
      setPendingDraft(draft);
    }
    setDraftPrompted(true);
  }, [draftPrompted, isEditMode]);

  const draftItemCount = pendingDraft?.items.length ?? 0;
  const { data: draftItemsData } = useItems(
    pendingDraft
      ? { ids: pendingDraft.items.join(','), is_archived: false }
      : { is_archived: false },
    1,
    draftItemCount > 0 ? draftItemCount : 50
  );

  const handleResumeDraft = useCallback(() => {
    if (!pendingDraft || !draftItemsData?.items) return;
    const byId = new Map(draftItemsData.items.map((i) => [i.id, i]));
    const resumedItems: StudioItem[] = pendingDraft.items
      .map((id) => byId.get(id))
      .filter((item): item is NonNullable<typeof item> => item !== undefined)
      .map((item) => ({
        id: item.id,
        type: item.type,
        name: item.name ?? null,
        thumbnail_url: item.thumbnail_url ?? null,
        image_url: item.image_url ?? null,
        medium_url: item.medium_url ?? null,
        primary_color: item.primary_color ?? null,
      }));
    dispatch({
      type: 'LOAD',
      state: {
        items: resumedItems,
        layout: sanitizeLayout(pendingDraft.layout),
        name: pendingDraft.name,
        occasion: pendingDraft.occasion,
        seasons: normalizeSeasons(pendingDraft.seasons ?? []),
      },
    });
    setPendingDraft(null);
  }, [pendingDraft, draftItemsData]);

  const handleDiscardDraft = useCallback(() => {
    clearDraft();
    setPendingDraft(null);
  }, []);

  useEffect(() => {
    if (isEditMode) return;
    if (!state.isDirty) return;
    const timer = setTimeout(() => {
      saveDraft({
        items: state.items.map((i) => i.id),
        layout: state.layout,
        name: state.name,
        occasion: state.occasion,
        seasons: state.seasons,
      });
    }, 500);
    return () => clearTimeout(timer);
  }, [
    state.isDirty,
    state.items,
    state.layout,
    state.name,
    state.occasion,
    state.seasons,
    isEditMode,
  ]);

  const selectedIds = useMemo(
    () => new Set(state.items.map((i) => i.id)),
    [state.items]
  );

  const handleToggle = useCallback((item: Item) => {
    const existing = state.items.find((i) => i.id === item.id);
    // A spot picked in the photo sends the garment there, even one already on the board.
    setPhotoPins((pins) => {
      const { [item.id]: _previous, ...others } = pins;
      return photoPoint ? { ...others, [item.id]: photoPoint } : others;
    });
    setPhotoPoint(null);
    if (photoPoint) scrollToWhenStacked(photoSection.current);
    if (existing) {
      if (photoPoint) {
        dispatch({ type: 'PIN_ITEM', itemId: item.id, at: photoPoint });
        return;
      }
      dispatch({ type: 'REMOVE_ITEM', itemId: item.id });
      return;
    }
    dispatch({
      type: 'ADD_ITEM',
      at: photoPoint ?? undefined,
      item: {
        id: item.id,
        type: item.type,
        name: item.name ?? null,
        thumbnail_url: item.thumbnail_url ?? null,
        image_url: item.image_url ?? null,
        medium_url: item.medium_url ?? null,
        primary_color: item.primary_color ?? null,
      },
    });
  }, [state.items, photoPoint]);

  const savedPhotoUrl = isEditMode
    ? (editOutfit?.photo_medium_url ?? editOutfit?.photo_url ?? null)
    : null;
  const shownPhoto = photoPreview ?? (photoRemoved ? null : savedPhotoUrl);
  const shownPins: PhotoPin[] = shownPhoto
    ? state.items
        .filter((item) => photoPins[item.id])
        .map((item) => ({
          itemId: item.id,
          at: photoPins[item.id],
          name: item.name || typeLabel(item.type),
          thumbnailUrl: item.thumbnail_url ?? null,
        }))
    : [];

  const handlePhotoPoint = (point: BoardPoint | null) => {
    setPhotoPoint(point);
    if (point) scrollToWhenStacked(wardrobeSection.current);
  };

  const handleChoosePhoto = (file: File) => {
    setPhotoFile(file);
    setPhotoRemoved(false);
    setPhotoPoint(null);
    setPhotoPins({});
  };

  const handleRemovePhoto = () => {
    setPhotoFile(null);
    setPhotoRemoved(true);
    setPhotoPoint(null);
    setPhotoPins({});
  };

  /** Brings the outfit's photo in line with the Studio's; says so if it could not. */
  const savePhoto = async (outfitId: string) => {
    try {
      if (photoFile) {
        await setPhotoMutation.mutateAsync({ id: outfitId, kind: 'look', file: photoFile });
      } else if (photoRemoved && savedPhotoUrl) {
        await removePhotoMutation.mutateAsync({ id: outfitId, kind: 'look' });
      }
    } catch (error) {
      toast.error(
        describeError(error, photoFile ? t('photo.uploadFailed') : t('photo.removeFailed'))
      );
    }
  };

  const handleSave = async (markWorn: boolean) => {
    if (state.items.length === 0) {
      toast.error(t('new.validation.needItem'));
      return;
    }
    if (!state.occasion) {
      toast.error(t('new.validation.needOccasion'));
      return;
    }

    if (isEditMode && editId) {
      try {
        await patchMutation.mutateAsync({
          id: editId,
          payload: {
            name: state.name.trim() || undefined,
            items: state.items.map((i) => i.id),
            layout: state.layout,
            seasons: seasonsToSend(state.seasons, loadedSeasons.current),
          },
        });
        await savePhoto(editId);
        toast.success(t('new.outfitUpdated'));
        router.push(`/dashboard/outfits/${editId}`);
      } catch (error) {
        if (isWornImmutableError(error)) {
          setWornConflictOpen(true);
          return;
        }
        toast.error(describeError(error, t('new.saveError')));
      }
      return;
    }

    if (!markWorn && !state.name.trim()) {
      toast.error(t('new.nameRequired'));
      return;
    }

    try {
      const created = await createMutation.mutateAsync({
        items: state.items.map((i) => i.id),
        occasion: state.occasion,
        name: state.name.trim() || undefined,
        scheduled_for: markWorn ? getUserToday() : null,
        mark_worn: markWorn,
        layout: state.layout,
        seasons: state.seasons,
      });
      clearDraft();
      await savePhoto(created.id);
      toast.success(markWorn ? t('new.savedAndMarkedWorn') : t('new.savedToLookbook'));
      router.push(
        markWorn
          ? '/dashboard/outfits?filter=worn'
          : '/dashboard/outfits?filter=my-looks'
      );
    } catch (error) {
      toast.error(describeError(error, t('new.saveError')));
    }
  };

  const mutationPending =
    (isEditMode ? patchMutation.isPending : createMutation.isPending) ||
    setPhotoMutation.isPending ||
    removePhotoMutation.isPending;
  // Only a garment still on the board holds the save while its background is removed.
  const removingOnBoard = backgroundRemoval.removing.filter((id) =>
    state.items.some((item) => item.id === id)
  );
  // An item whose background is being removed is not accepted in an outfit until it is done.
  const canSave =
    state.items.length > 0 &&
    state.occasion !== null &&
    !mutationPending &&
    removingOnBoard.length === 0;

  const editPhase = isEditMode
    ? computeEditLoadPhase({
        isLoading: editLoading,
        isError: editIsError,
        errorStatus: editErrorStatus,
        hasData: !!editOutfit,
        isWorn: editOutfitIsWorn,
        editLoaded,
      })
    : 'ready';

  if (isEditMode && editPhase === 'loading') {
    return (
      <div className="flex items-center justify-center h-[60vh]">
        <Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
      </div>
    );
  }

  if (isEditMode && editPhase === 'missing') {
    return (
      <div className="flex flex-col items-center justify-center h-[60vh] px-4 text-center">
        <AlertCircle className="h-10 w-10 text-muted-foreground mb-3" />
        <h2 className="text-lg font-semibold mb-1">{t('new.errors.notFound')}</h2>
        <p className="text-sm text-muted-foreground mb-4 max-w-md">
          {t('new.errors.notFoundDesc')}
        </p>
        <Button asChild>
          <Link href="/dashboard/outfits">{t('new.errors.backToOutfits')}</Link>
        </Button>
      </div>
    );
  }

  if (isEditMode && editPhase === 'error') {
    const isAuthError = editErrorStatus === 401 || editErrorStatus === 403;
    const headline = isAuthError
      ? t('new.errors.cannotEdit')
      : t('new.errors.couldNotLoad');
    const body = isAuthError
      ? t('new.errors.couldNotLoadDesc')
      : t('new.errors.genericError');
    return (
      <div className="flex flex-col items-center justify-center h-[60vh] px-4 text-center">
        <AlertTriangle className="h-10 w-10 text-destructive mb-3" />
        <h2 className="text-lg font-semibold mb-1">{headline}</h2>
        <p className="text-sm text-muted-foreground mb-4 max-w-md">{body}</p>
        <div className="flex gap-2">
          {!isAuthError && (
            <Button variant="outline" onClick={() => refetchEdit()}>
              {tc('tryAgain')}
            </Button>
          )}
          <Button asChild>
            <Link href="/dashboard/outfits">{t('new.errors.backToOutfits')}</Link>
          </Button>
        </div>
      </div>
    );
  }

  if (isEditMode && editPhase === 'wornImmutable' && editOutfit && editId) {
    return (
      <>
        <div className="flex flex-col items-center justify-center h-[60vh] px-4 text-center">
          <AlertCircle className="h-10 w-10 text-muted-foreground mb-3" />
          <h2 className="text-lg font-semibold mb-1">{t('new.worn.title')}</h2>
          <p className="text-sm text-muted-foreground mb-4 max-w-md">
            {t('new.worn.description')}
          </p>
          <div className="flex gap-2">
            <Button variant="outline" asChild>
              <Link href={`/dashboard/outfits/${editId}`}>{t('new.worn.backToOutfit')}</Link>
            </Button>
            <Button onClick={() => setCloneDialogOpen(true)}>{t('new.worn.saveAsNew')}</Button>
          </div>
        </div>
        <CloneToLookbookDialog
          open={cloneDialogOpen}
          sourceOutfitId={editId}
          sourceOccasion={editOutfit.occasion}
          onClose={() => setCloneDialogOpen(false)}
          onSuccess={(newId) => router.push(`/dashboard/outfits/${newId}`)}
        />
      </>
    );
  }

  const cancelHref = isEditMode && editId ? `/dashboard/outfits/${editId}` : '/dashboard/outfits';

  return (
    <div className="space-y-6">
      {/* Laid out like the other pages' headers (e.g. the wardrobe): a large title on the
          left, the actions, cancel included, at their normal size on the right. */}
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div className="min-w-0">
          <h1 className="text-2xl font-bold tracking-tight">
            {isEditMode ? t('new.editOutfit') : t('new.studio')}
          </h1>
          {/* Always one line of text, like the wardrobe's item count: what is missing to
              save, or how many items the outfit has. */}
          <p className="min-h-[1.25rem] text-sm text-muted-foreground">
            {state.items.length === 0 && state.occasion === null
              ? t('new.validation.needItemAndOccasion')
              : state.items.length === 0
                ? t('new.validation.needItem')
                : state.occasion === null
                  ? t('new.validation.needOccasion')
                  : t('new.itemCount', { count: state.items.length })}
          </p>
        </div>
        <div className="flex items-center gap-2">
          {!isEditMode && (
            <Button
              variant="outline"
              disabled={!canSave}
              onClick={() => handleSave(true)}
            >
              {mutationPending ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                t('new.wearToday')
              )}
            </Button>
          )}
          <Button disabled={!canSave} onClick={() => handleSave(false)}>
            {mutationPending ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : isEditMode ? (
              t('new.saveChanges')
            ) : (
              t('new.saveToLookbook')
            )}
          </Button>
          <Button variant="ghost" asChild>
            <Link href={cancelHref}>{tc('cancel')}</Link>
          </Button>
        </div>
      </div>

      {pendingDraft && (
        <div className="rounded-lg border border-blue-200 bg-blue-50 px-4 py-3 flex items-center justify-between gap-4">
          <p className="text-sm text-blue-900">
            {t('new.draft.found')}
          </p>
          <div className="flex gap-2">
            <Button size="sm" variant="outline" onClick={handleDiscardDraft}>
              {t('new.draft.startFresh')}
            </Button>
            <Button size="sm" onClick={handleResumeDraft}>
              {t('new.draft.resume')}
            </Button>
          </div>
        </div>
      )}

      {/* As in a collage editor: the board on the left, the details and the wardrobe to
          pick from on the right, the wardrobe scrolling on its own so the board stays in view. */}
      <div className="grid grid-cols-1 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)] gap-6">
        <div>
          <h2 className="text-sm font-semibold text-muted-foreground mb-2 uppercase tracking-wide">
            {t('new.tabs.canvas')}
          </h2>
          <CanvasPanel
            items={state.items}
            layout={state.layout}
            onRemove={(id) => dispatch({ type: 'REMOVE_ITEM', itemId: id })}
            onPlace={(id, placement) =>
              dispatch({ type: 'PLACE_ITEM', itemId: id, placement })
            }
            unfitted={state.unfitted}
            onFit={(id, placement) =>
              dispatch({ type: 'FIT_ITEM', itemId: id, placement })
            }
            onRestack={(id, direction) =>
              dispatch({ type: 'RESTACK_ITEM', itemId: id, direction })
            }
            onRemoveBackground={backgroundRemoval.start ?? undefined}
            removingBackground={removingOnBoard}
          />
          <div ref={photoSection} className="mt-6 scroll-mt-20">
            <h2 className="text-sm font-semibold text-muted-foreground mb-2 uppercase tracking-wide">
              {t('photo.title')}
            </h2>
            <PhotoPanel
              photoUrl={shownPhoto}
              onChoose={handleChoosePhoto}
              onRemove={handleRemovePhoto}
              point={photoPoint}
              onPoint={handlePhotoPoint}
              pins={shownPins}
            />
          </div>
        </div>
        <div className="space-y-6">
          <div>
            <h2 className="text-sm font-semibold text-muted-foreground mb-2 uppercase tracking-wide">
              {t('new.tabs.details')}
            </h2>
            <DetailsPanel
              items={state.items}
              name={state.name}
              occasion={state.occasion}
              seasons={state.seasons}
              onSeasonToggle={(season) => dispatch({ type: 'TOGGLE_SEASON', season })}
              onNameChange={(n) => dispatch({ type: 'SET_NAME', name: n })}
              onOccasionChange={(o) =>
                dispatch({ type: 'SET_OCCASION', occasion: o })
              }
              onAiMerge={(merged) =>
                dispatch({ type: 'REPLACE_CANVAS', items: merged })
              }
            />
          </div>
          <div ref={wardrobeSection} className="scroll-mt-20">
            <h2 className="text-sm font-semibold text-muted-foreground mb-2 uppercase tracking-wide">
              {t('new.tabs.yourWardrobe')}
            </h2>
            <ItemPicker
              selectedIds={selectedIds}
              onToggle={handleToggle}
              hideNeedsWash={true}
              emptyMessage={t('new.tabs.emptyWardrobe')}
              heightClass="h-[min(60vh,640px)]"
            />
          </div>
        </div>
      </div>

      <AlertDialog open={wornConflictOpen} onOpenChange={setWornConflictOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t('new.worn.title')}</AlertDialogTitle>
            <AlertDialogDescription>
              {t('new.worn.description')}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t('new.discardChanges')}</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => {
                setWornConflictOpen(false);
                setCloneDialogOpen(true);
              }}
            >
              {t('new.worn.saveAsNew')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      {isEditMode && editId && editOutfit && (
        <CloneToLookbookDialog
          open={cloneDialogOpen}
          sourceOutfitId={editId}
          sourceOccasion={editOutfit.occasion}
          onClose={() => setCloneDialogOpen(false)}
          onSuccess={(newId) => router.push(`/dashboard/outfits/${newId}`)}
        />
      )}
    </div>
  );
}
