'use client';

import { useState, useCallback, useEffect, useRef } from 'react';
import { useDropzone } from 'react-dropzone';
import { Upload, X, Loader2, CheckCircle2, AlertCircle, Image as ImageIcon } from 'lucide-react';
import { toast } from 'sonner';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Progress } from '@/components/ui/progress';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { ScrollArea } from '@/components/ui/scroll-area';
import { PhotoGroupEditor, type PreviewPhoto } from '@/components/photo-group-editor';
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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import {
  useCreateItem,
  useBulkCreateItems,
  BulkUploadResponse,
  type BulkUploadResult,
} from '@/lib/hooks/use-items';
import { translateCode, type ErrorTranslator } from '@/lib/errors';
import { useClothingTypes, useClothingColors } from '@/lib/hooks/use-translated-constants';
import { parsePrice } from '@/lib/currency';
import { ACCEPTED_IMAGE_TYPES } from '@/lib/image-types';
import { addPhotos, removePhotos, type PhotoGroups } from '@/lib/photo-groups';
import { useSuggestPhotoGroups } from '@/lib/hooks/use-photo-groups';
import { useTranslations } from 'next-intl';
import { useAiUiEnabled } from '@/lib/hooks/use-features';

interface AddItemDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

export function AddItemDialog({ open, onOpenChange }: AddItemDialogProps) {
  const t = useTranslations('wardrobe.addItem');
  const tc = useTranslations('common');
  const tq = useTranslations('wardrobe.uploadQueue');
  const te = useTranslations('errors') as unknown as ErrorTranslator;
  const tDetail = useTranslations('wardrobe.itemDetail');
  const clothingTypes = useClothingTypes();
  const clothingColors = useClothingColors();
  const aiUiEnabled = useAiUiEnabled();
  // Single upload state
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<string | null>(null);
  const [type, setType] = useState('');
  const [name, setName] = useState('');
  const [brand, setBrand] = useState('');
  const [primaryColor, setPrimaryColor] = useState('');
  const [notes, setNotes] = useState('');
  const [purchaseDate, setPurchaseDate] = useState('');
  const [purchasePrice, setPurchasePrice] = useState('');
  const [secondhand, setSecondhand] = useState(false);

  // Bulk upload state
  const [bulkFiles, setBulkFiles] = useState<PreviewPhoto[]>([]);
  const [bulkGroups, setBulkGroups] = useState<PhotoGroups>([]);
  const [bulkResult, setBulkResult] = useState<BulkUploadResponse | null>(null);
  const [skipAi, setSkipAi] = useState(false);
  const [activeTab, setActiveTab] = useState('single');
  const [showCloseConfirm, setShowCloseConfirm] = useState(false);

  // Track blob URLs for cleanup on unmount
  const blobUrlsRef = useRef<Set<string>>(new Set());

  const createItem = useCreateItem();
  const bulkCreateItems = useBulkCreateItems();
  const suggestGroups = useSuggestPhotoGroups(bulkGroups, setBulkGroups);

  // Cleanup blob URLs on unmount to prevent memory leaks
  useEffect(() => {
    return () => {
      blobUrlsRef.current.forEach((url) => URL.revokeObjectURL(url));
      blobUrlsRef.current.clear();
    };
  }, []);

  // Single file drop handler
  const onDropSingle = useCallback((acceptedFiles: File[]) => {
    const file = acceptedFiles[0];
    if (file) {
      setFile(file);
      const reader = new FileReader();
      reader.onloadend = () => {
        setPreview(reader.result as string);
      };
      reader.readAsDataURL(file);
    }
  }, []);

  // Bulk file drop handler
  const onDropBulk = useCallback((acceptedFiles: File[]) => {
    const newFiles: PreviewPhoto[] = acceptedFiles.map((file) => {
      const preview = URL.createObjectURL(file);
      blobUrlsRef.current.add(preview);
      return {
        file,
        preview,
        id: `${file.name}-${Date.now()}-${Math.random()}`,
      };
    });
    setBulkFiles((prev) => [...prev, ...newFiles]);
    setBulkGroups((prev) => addPhotos(prev, newFiles.map((f) => f.id)));
  }, []);

  const { getRootProps: getSingleRootProps, getInputProps: getSingleInputProps, isDragActive: isSingleDragActive } = useDropzone({
    onDrop: onDropSingle,
    accept: ACCEPTED_IMAGE_TYPES,
    maxFiles: 1,
    multiple: false,
  });

  const { getRootProps: getBulkRootProps, getInputProps: getBulkInputProps, isDragActive: isBulkDragActive } = useDropzone({
    onDrop: onDropBulk,
    accept: ACCEPTED_IMAGE_TYPES,
    multiple: true,
  });

  const handleSingleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();

    if (!file) return;
    const price = parsePrice(purchasePrice);
    if (price === undefined) {
      toast.error(tDetail('invalidPrice'));
      return;
    }

    const formData = new FormData();
    formData.append('image', file);
    // Type is optional - AI will detect if not provided
    if (type) formData.append('type', type);
    if (name) formData.append('name', name);
    if (brand) formData.append('brand', brand);
    if (primaryColor) formData.append('primary_color', primaryColor);
    if (notes) formData.append('notes', notes);
    if (purchaseDate) formData.append('purchase_date', purchaseDate);
    if (price) formData.append('purchase_price', price);
    if (secondhand) formData.append('secondhand', 'true');

    try {
      await createItem.mutateAsync(formData);
      handleClose();
    } catch (error) {
      console.error('Failed to create item:', error);
    }
  };

  const failureText = (result: BulkUploadResult): string => {
    const name = result.filename;
    if (result.failure) {
      return translateCode(result.failure.code, result.failure.params, te) ?? tq('failure.generic', { name });
    }
    switch (result.error_code) {
      case 'duplicate':
        return tq('failure.duplicate', { name });
      case 'main_photo_duplicate':
        return tq('failure.mainPhotoDuplicate', { name });
      case 'unsupported_format':
        return tq('failure.unsupportedFormat', { name });
      default:
        return tq('failure.generic', { name });
    }
  };

  const handleBulkSubmit = async () => {
    if (bulkFiles.length === 0) return;

    try {
      const fileById = new Map(bulkFiles.map((f) => [f.id, f.file]));
      const entries = bulkGroups.flatMap((group) =>
        group.flatMap((id) => {
          const file = fileById.get(id);
          // Photo ids are unique, so the main photo's names its group.
          return file ? [{ file, groupKey: group.length > 1 ? group[0] : undefined }] : [];
        })
      );
      const result = await bulkCreateItems.mutateAsync({
        files: entries.map((entry) => entry.file),
        groupKeys: entries.map((entry) => entry.groupKey),
        skipAi,
      });

      if (result.staged > 0) {
        toast.success(t('bulk.queued', { count: result.staged }));
      }

      if (result.unprotected) {
        // These files couldn't be durably staged and went through today's
        // direct upload path instead - it already has a real result to show,
        // same results screen as before.
        const { successful, failed } = result.unprotected;
        if (failed === 0) {
          toast.success(t('bulk.allSuccess', { count: successful }));
        } else if (successful === 0) {
          toast.error(t('bulk.allFailed', { count: failed }));
        } else {
          toast.warning(t('bulk.partial', { success: successful, failed }));
        }
        setBulkResult(result.unprotected);
      } else {
        // Everything was staged - nothing to review synchronously, the
        // dashboard-wide upload indicator now owns reporting progress.
        handleClose();
      }
    } catch (error) {
      console.error('Failed to bulk upload:', error);
      toast.error(t('bulk.uploadError'));
    }
  };

  // Check if there are unsaved files that would be lost on close
  const hasUnsavedFiles = (file !== null) || (bulkFiles.length > 0 && !bulkResult);

  const handleCloseRequest = () => {
    // Show confirmation if there are unsaved files and not currently uploading
    if (hasUnsavedFiles && !createItem.isPending && !bulkCreateItems.isPending) {
      setShowCloseConfirm(true);
    } else {
      handleClose();
    }
  };

  const handleClose = () => {
    // Single upload cleanup
    setFile(null);
    setPreview(null);
    setType('');
    setName('');
    setBrand('');
    setPrimaryColor('');
    setNotes('');
    setPurchaseDate('');
    setPurchasePrice('');
    setSecondhand(false);

    // Bulk upload cleanup - also clean up from the ref
    bulkFiles.forEach((f) => {
      URL.revokeObjectURL(f.preview);
      blobUrlsRef.current.delete(f.preview);
    });
    setBulkFiles([]);
    setBulkGroups([]);
    // An answer still on its way is about photos that are gone.
    suggestGroups.reset();
    setBulkResult(null);
    setSkipAi(false);
    setActiveTab('single');
    setShowCloseConfirm(false);

    onOpenChange(false);
  };

  const clearSingleFile = () => {
    setFile(null);
    setPreview(null);
  };

  const askForGroups = () => {
    // The mutation cache reports a failure; the photos stay as they were.
    suggestGroups.mutate(bulkFiles, {
      onSuccess: ({ items, changed }) => {
        if (changed) {
          toast.success(t('bulk.groups.grouped', { count: items }));
        } else {
          toast.info(t('bulk.groups.noneFound'));
        }
      },
    });
  };

  const removeBulkFiles = (ids: ReadonlySet<string>) => {
    bulkFiles
      .filter((f) => ids.has(f.id))
      .forEach((f) => {
        URL.revokeObjectURL(f.preview);
        blobUrlsRef.current.delete(f.preview);
      });
    setBulkFiles((prev) => prev.filter((f) => !ids.has(f.id)));
    setBulkGroups((prev) => removePhotos(prev, ids));
  };

  const clearBulkFiles = () => {
    bulkFiles.forEach((f) => {
      URL.revokeObjectURL(f.preview);
      blobUrlsRef.current.delete(f.preview);
    });
    setBulkFiles([]);
    setBulkGroups([]);
    setBulkResult(null);
    setSkipAi(false);
  };

  return (
    <>
    <Dialog open={open} onOpenChange={handleCloseRequest}>
      <DialogContent className="sm:max-w-lg max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t('title')}</DialogTitle>
          <DialogDescription>
            {t('subtitle')}
          </DialogDescription>
        </DialogHeader>

        <Tabs value={activeTab} onValueChange={setActiveTab}>
          <TabsList className="grid w-full grid-cols-2">
            <TabsTrigger value="single">{t('singleItem')}</TabsTrigger>
            <TabsTrigger value="bulk">{t('bulkUpload')}</TabsTrigger>
          </TabsList>

          {/* Single Item Upload */}
          <TabsContent value="single" className="space-y-4">
            <form onSubmit={handleSingleSubmit} className="space-y-4">
              {!preview ? (
                <div
                  {...getSingleRootProps()}
                  className={`border-2 border-dashed rounded-lg p-8 text-center cursor-pointer transition-colors ${
                    isSingleDragActive
                      ? 'border-primary bg-primary/5'
                      : 'border-muted-foreground/25 hover:border-primary/50'
                  }`}
                >
                  <input {...getSingleInputProps()} />
                  <Upload className="mx-auto h-12 w-12 text-muted-foreground" />
                  <p className="mt-2 text-sm text-muted-foreground">
                    {isSingleDragActive
                      ? t('dropzoneActive')
                      : t('dropzone')}
                  </p>
                  <p className="mt-1 text-xs text-muted-foreground">
                    {t('formatHint')}
                  </p>
                </div>
              ) : (
                <div className="relative">
                  <img
                    src={preview}
                    alt={t('previewAlt')}
                    className="w-full h-48 object-contain rounded-lg bg-white"
                  />
                  <Button
                    type="button"
                    variant="destructive"
                    size="icon"
                    className="absolute top-2 right-2 h-8 w-8"
                    onClick={clearSingleFile}
                    aria-label={t('removePhoto')}
                  >
                    <X className="h-4 w-4" />
                  </Button>
                </div>
              )}

              <div className="space-y-3">
                <div className="space-y-2">
                  <Label htmlFor="type">{aiUiEnabled ? t('typeLabel') : tDetail('type')}</Label>
                  <Select value={type} onValueChange={setType}>
                    <SelectTrigger>
                      <SelectValue placeholder={aiUiEnabled ? t('letAiDetect') : t('selectPlaceholder')} />
                    </SelectTrigger>
                    <SelectContent>
                      {clothingTypes.map((ct) => (
                        <SelectItem key={ct.value} value={ct.value}>
                          {ct.label}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>

                <div className="space-y-2">
                  <Label htmlFor="name">{t('namePlaceholder')}</Label>
                  <Input
                    id="name"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder={t('nameInputPlaceholder')}
                  />
                </div>

                <div className="grid grid-cols-2 gap-3">
                  <div className="space-y-2">
                    <Label htmlFor="brand">{t('brandPlaceholder')}</Label>
                    <Input
                      id="brand"
                      value={brand}
                      onChange={(e) => setBrand(e.target.value)}
                      placeholder={t('brandInputPlaceholder')}
                    />
                  </div>

                  <div className="space-y-2">
                    <Label htmlFor="color">{t('primaryColor')}</Label>
                    <Select value={primaryColor} onValueChange={setPrimaryColor}>
                      <SelectTrigger>
                        <SelectValue placeholder={t('selectPlaceholder')} />
                      </SelectTrigger>
                      <SelectContent>
                        {clothingColors.map((c) => (
                          <SelectItem key={c.value} value={c.value}>
                            <div className="flex items-center gap-2">
                              <div
                                className="w-3 h-3 rounded-full border"
                                style={{ backgroundColor: c.hex }}
                              />
                              {c.name}
                            </div>
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                </div>

                <div className="space-y-2">
                  <Label htmlFor="notes">{t('notesPlaceholder')}</Label>
                  <Input
                    id="notes"
                    value={notes}
                    onChange={(e) => setNotes(e.target.value)}
                    placeholder={t('notesInputPlaceholder')}
                  />
                </div>

                <div className="grid grid-cols-2 gap-3">
                  <div className="space-y-2">
                    <Label htmlFor="purchase-date">{tDetail('purchaseDate')}</Label>
                    <Input
                      id="purchase-date"
                      type="date"
                      value={purchaseDate}
                      onChange={(e) => setPurchaseDate(e.target.value)}
                    />
                  </div>
                  <div className="space-y-2">
                    <Label htmlFor="purchase-price">{tDetail('purchasePrice')}</Label>
                    <Input
                      id="purchase-price"
                      type="text"
                      inputMode="decimal"
                      value={purchasePrice}
                      onChange={(e) => setPurchasePrice(e.target.value)}
                      placeholder="0.00"
                    />
                  </div>
                </div>

                <div className="flex items-center gap-2">
                  <Checkbox
                    id="secondhand"
                    checked={secondhand}
                    onCheckedChange={(checked) => setSecondhand(checked === true)}
                  />
                  <Label htmlFor="secondhand" className="font-normal">
                    {tDetail('secondhand')}
                  </Label>
                </div>
              </div>

              <div className="flex justify-end gap-2 pt-2">
                <Button type="button" variant="outline" onClick={handleCloseRequest}>
                  {tc('cancel')}
                </Button>
                <Button
                  type="submit"
                  disabled={!file || createItem.isPending}
                >
                  {createItem.isPending ? (
                    <>
                      <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                      {t('uploading')}
                    </>
                  ) : (
                    t('submit')
                  )}
                </Button>
              </div>
            </form>
          </TabsContent>

          {/* Bulk Upload */}
          <TabsContent value="bulk" className="space-y-4">
            {!bulkResult ? (
              <>
                <div
                  {...getBulkRootProps()}
                  className={`border-2 border-dashed rounded-lg p-6 text-center cursor-pointer transition-colors ${
                    isBulkDragActive
                      ? 'border-primary bg-primary/5'
                      : 'border-muted-foreground/25 hover:border-primary/50'
                  }`}
                >
                  <input {...getBulkInputProps()} />
                  <Upload className="mx-auto h-10 w-10 text-muted-foreground" />
                  <p className="mt-2 text-sm text-muted-foreground">
                    {isBulkDragActive
                      ? t('dropzoneActive')
                      : t('dropzone')}
                  </p>
                </div>

                {bulkFiles.length > 0 && (
                  <div className="space-y-3">
                    <PhotoGroupEditor
                      photos={bulkFiles}
                      groups={bulkGroups}
                      onGroupsChange={setBulkGroups}
                      onRemove={removeBulkFiles}
                      onClear={clearBulkFiles}
                      onSuggest={aiUiEnabled ? askForGroups : undefined}
                      isSuggesting={suggestGroups.isPending}
                      disabled={bulkCreateItems.isPending}
                    />

                    {aiUiEnabled && (
                      <>
                        <div className="flex items-center gap-2">
                          <Checkbox
                            id="skip-ai"
                            checked={skipAi}
                            onCheckedChange={(checked) => setSkipAi(checked === true)}
                          />
                          <Label htmlFor="skip-ai" className="text-xs font-normal text-muted-foreground">
                            {t('bulk.skipAi')}
                          </Label>
                        </div>
                        {!skipAi && (
                          <p className="text-xs text-muted-foreground">
                            {t('bulk.hint')}
                          </p>
                        )}
                      </>
                    )}
                  </div>
                )}

                {bulkCreateItems.isPending && (
                  <div className="space-y-2">
                    <div className="flex items-center justify-between">
                      <div className="flex items-center gap-2">
                        <Loader2 className="h-4 w-4 animate-spin" />
                        <span className="text-sm">{t('bulk.uploadingCount', { count: bulkGroups.length })}</span>
                      </div>
                      <span className="text-sm text-muted-foreground">{bulkCreateItems.uploadProgress}%</span>
                    </div>
                    <Progress value={bulkCreateItems.uploadProgress} className="h-2" />
                  </div>
                )}

                <div className="flex justify-end gap-2 pt-2">
                  <Button type="button" variant="outline" onClick={handleCloseRequest}>
                    {tc('cancel')}
                  </Button>
                  <Button
                    onClick={handleBulkSubmit}
                    disabled={
                      bulkFiles.length === 0 || bulkCreateItems.isPending || suggestGroups.isPending
                    }
                  >
                    {bulkCreateItems.isPending ? (
                      <>
                        <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                        {t('uploading')}
                      </>
                    ) : (
                      <>
                        <Upload className="mr-2 h-4 w-4" />
                        {t('bulk.uploadButton', { count: bulkGroups.length })}
                      </>
                    )}
                  </Button>
                </div>
              </>
            ) : (
              /* Bulk Upload Results */
              <div className="space-y-4">
                <div className="flex items-center justify-center gap-3 py-4">
                  {bulkResult.failed === 0 ? (
                    <CheckCircle2 className="h-12 w-12 text-green-500" />
                  ) : bulkResult.successful === 0 ? (
                    <AlertCircle className="h-12 w-12 text-destructive" />
                  ) : (
                    <AlertCircle className="h-12 w-12 text-yellow-500" />
                  )}
                </div>

                <div className="text-center">
                  <p className="text-lg font-medium">
                    {t('bulk.resultSuccess', { success: bulkResult.successful, total: bulkResult.total })}
                  </p>
                  {bulkResult.failed > 0 && (
                    <p className="text-sm text-muted-foreground">
                      {t('bulk.resultFailed', { count: bulkResult.failed })}
                    </p>
                  )}
                </div>

                <ScrollArea className="h-[200px] rounded-md border">
                  <div className="p-3 space-y-2">
                    {bulkResult.results.map((result, index) => (
                      <div
                        key={index}
                        className={`flex items-center gap-3 p-2 rounded-md ${
                          result.success ? 'bg-green-500/10' : 'bg-destructive/10'
                        }`}
                      >
                        {result.success ? (
                          <CheckCircle2 className="h-4 w-4 text-green-500 shrink-0" />
                        ) : (
                          <AlertCircle className="h-4 w-4 text-destructive shrink-0" />
                        )}
                        <div className="flex-1 min-w-0">
                          <p className="text-sm font-medium truncate">{result.filename}</p>
                          {!result.success && (
                            <p className="text-xs text-destructive">{failureText(result)}</p>
                          )}
                        </div>
                        {result.item && (
                          <ImageIcon className="h-4 w-4 text-muted-foreground shrink-0" />
                        )}
                      </div>
                    ))}
                  </div>
                </ScrollArea>

                <div className="flex justify-end gap-2 pt-2">
                  <Button variant="outline" onClick={clearBulkFiles}>
                    {t('bulk.uploadMore')}
                  </Button>
                  <Button onClick={handleClose}>
                    {tc('done')}
                  </Button>
                </div>
              </div>
            )}
          </TabsContent>
        </Tabs>
      </DialogContent>
    </Dialog>

    <AlertDialog open={showCloseConfirm} onOpenChange={setShowCloseConfirm}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t('bulk.discardConfirm.title')}</AlertDialogTitle>
          <AlertDialogDescription>
            {activeTab === 'single'
              ? t('bulk.discardConfirm.singleImage')
              : t('bulk.discardConfirm.imageCount', { count: bulkFiles.length })}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>{t('bulk.discardConfirm.keepEditing')}</AlertDialogCancel>
          <AlertDialogAction onClick={handleClose}>{t('bulk.discardConfirm.discard')}</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
    </>
  );
}
