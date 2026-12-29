'use client';

import { useState } from 'react';
import { toast } from 'sonner';
import {
  Bell,
  Plus,
  Trash2,
  Clock,
  Loader2,
  Settings2,
  Calendar,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card';
import { Switch } from '@/components/ui/switch';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog';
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
import { Skeleton } from '@/components/ui/skeleton';
import {
  useNotificationSettings,
  useCreateNotificationSetting,
  useUpdateNotificationSetting,
  useDeleteNotificationSetting,
  useTestNotificationSetting,
  useSchedules,
  useCreateSchedule,
  useUpdateSchedule,
  useDeleteSchedule,
  Schedule,
} from '@/lib/hooks/use-notifications';
import { ChannelCard } from '@/components/notifications/channel-card';
import { useUserProfile } from '@/lib/hooks/use-user';
import { useScheduledOutfitsEnabled } from '@/lib/hooks/use-features';
import { useOccasionLabel, useOccasions } from '@/lib/hooks/use-translated-constants';
import { useTranslations } from 'next-intl';
import { useDescribeError } from '@/lib/errors';
import { AddChannelDialog, ChannelFormData } from '@/components/notifications/add-channel-dialog';

const DAY_KEYS = [
  { value: 0, key: 'monday' as const },
  { value: 1, key: 'tuesday' as const },
  { value: 2, key: 'wednesday' as const },
  { value: 3, key: 'thursday' as const },
  { value: 4, key: 'friday' as const },
  { value: 5, key: 'saturday' as const },
  { value: 6, key: 'sunday' as const },
];

function ScheduleCard({
  schedule,
  onToggle,
  onToggleDayBefore,
  onDelete,
  readOnly,
}: {
  schedule: Schedule;
  onToggle: (enabled: boolean) => void;
  onToggleDayBefore: (notify_day_before: boolean) => void;
  onDelete: () => void;
  readOnly: boolean;
}) {
  const t = useTranslations('notifications');
  const occasionLabel = useOccasionLabel();
  const day = DAY_KEYS.find((d) => d.value === schedule.day_of_week);

  // Calculate which day the notification actually comes
  const notifyDay = schedule.notify_day_before
    ? DAY_KEYS[(schedule.day_of_week + 6) % 7] // Previous day
    : day;

  return (
    <div className="p-4 border rounded-lg space-y-3">
      {/* Top row: Day info and main toggle */}
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-3">
          <div className="p-2 rounded-lg bg-muted">
            <Calendar className="h-4 w-4" />
          </div>
          <div>
            <p className="font-medium">{day ? t(`days.${day.key}`) : ''}</p>
            <p className="text-sm text-muted-foreground">
              {t('schedule.summary', {
                time: schedule.notification_time,
                occasion: occasionLabel(schedule.occasion),
              })}
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          {!readOnly && <Switch checked={schedule.enabled} onCheckedChange={onToggle} />}
          <Button
            variant="ghost"
            size="sm"
            onClick={onDelete}
            aria-label={t('schedule.deleteSchedule')}
          >
            <Trash2 className="h-4 w-4 text-muted-foreground" />
          </Button>
        </div>
      </div>
      {/* Bottom row: Day before toggle */}
      {!readOnly && (
        <div className="flex items-center justify-between pt-2 border-t">
          <div className="flex items-center gap-2">
            <Switch
              id={`daybefore-${schedule.id}`}
              checked={schedule.notify_day_before}
              onCheckedChange={onToggleDayBefore}
            />
            <Label htmlFor={`daybefore-${schedule.id}`} className="text-sm cursor-pointer">
              {t('schedule.notifyDayBefore')}
            </Label>
          </div>
          {schedule.notify_day_before && (
            <span className="text-xs text-muted-foreground">
              {t('schedule.notifyDayEvening', { day: notifyDay ? t(`days.${notifyDay.key}`) : '' })}
            </span>
          )}
        </div>
      )}
    </div>
  );
}

interface ScheduleFormData {
  day_of_week: number;
  notification_time: string;
  occasion: string;
  enabled: boolean;
  notify_day_before: boolean;
}

function AddScheduleDialog({
  onAdd,
  isLoading,
}: {
  onAdd: (data: ScheduleFormData) => Promise<void>;
  isLoading: boolean;
}) {
  const t = useTranslations('notifications');
  const tc = useTranslations('common');
  const occasions = useOccasions();
  const [open, setOpen] = useState(false);
  const [time, setTime] = useState('07:00');
  const [occasion, setOccasion] = useState('casual');
  const [notifyDayBefore, setNotifyDayBefore] = useState(false);
  const [dayOfWeek, setDayOfWeek] = useState<number>(0);

  // Calculate which day notification comes on
  const notifyDay = notifyDayBefore
    ? DAY_KEYS[(dayOfWeek + 6) % 7] // Previous day
    : DAY_KEYS.find((d) => d.value === dayOfWeek);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await onAdd({
        day_of_week: dayOfWeek,
        notification_time: time,
        occasion,
        enabled: true,
        notify_day_before: notifyDayBefore,
      });
      // Close and reset on success
      setOpen(false);
      setTime('07:00');
      setOccasion('casual');
      setNotifyDayBefore(false);
    } catch {
      // Error handled by parent via toast
    }
  };

  const closeAndReset = () => {
    setOpen(false);
    setTime('07:00');
    setOccasion('casual');
    setNotifyDayBefore(false);
  };

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="outline">
          <Plus className="h-4 w-4 mr-2" />
          {t('schedule.addSchedule')}
        </Button>
      </DialogTrigger>
      <DialogContent>
        <form onSubmit={handleSubmit}>
          <DialogHeader>
            <DialogTitle>{t('schedule.addSchedule')}</DialogTitle>
            <DialogDescription>
              {t('schedule.dialogDescription')}
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-4 py-4">
            <div className="space-y-2">
              <Label>{t('schedule.dayLabel')}</Label>
              <Select
                value={String(dayOfWeek)}
                onValueChange={(v) => setDayOfWeek(parseInt(v))}
              >
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {DAY_KEYS.map((day) => (
                    <SelectItem key={day.value} value={String(day.value)}>
                      {t(`days.${day.key}`)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="space-y-2">
              <Label htmlFor="time">{t('schedule.timeLabel')}</Label>
              <Input
                id="time"
                type="time"
                value={time}
                onChange={(e) => setTime(e.target.value)}
              />
            </div>
            <div className="space-y-2">
              <Label>{t('schedule.occasionLabel')}</Label>
              <Select value={occasion} onValueChange={setOccasion}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {occasions.map((o) => (
                    <SelectItem key={o.value} value={o.value}>
                      {o.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="flex items-center justify-between p-3 border rounded-lg bg-muted/50">
              <div className="space-y-0.5">
                <Label htmlFor="notify-day-before">{t('schedule.notifyDayBefore')}</Label>
                <p className="text-xs text-muted-foreground">
                  {t('schedule.notifyDayBeforeDesc')}
                </p>
              </div>
              <Switch
                id="notify-day-before"
                checked={notifyDayBefore}
                onCheckedChange={setNotifyDayBefore}
              />
            </div>
            {notifyDayBefore && (
              <p className="text-sm text-muted-foreground bg-muted/30 p-2 rounded">
                {t('schedule.notifyDayBeforeInfo', { notifyDay: notifyDay ? t(`days.${notifyDay.key}`) : '', time, outfitDay: (() => { const d = DAY_KEYS.find(d => d.value === dayOfWeek); return d ? t(`days.${d.key}`) : ''; })() })}
              </p>
            )}
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={closeAndReset} disabled={isLoading}>
              {tc('cancel')}
            </Button>
            <Button type="submit" disabled={isLoading}>
              {isLoading ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin mr-2" />
                  {tc('adding')}
                </>
              ) : (
                t('schedule.addSchedule')
              )}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export default function NotificationsPage() {
  const t = useTranslations('notifications');
  const tc = useTranslations('common');
  const describe = useDescribeError();
  const { data: settings, isLoading: loadingSettings } = useNotificationSettings();
  const { data: schedules, isLoading: loadingSchedules } = useSchedules();
  const { data: userProfile } = useUserProfile();
  const scheduledOutfits = useScheduledOutfitsEnabled();
  const schedulesReadOnly = scheduledOutfits === false;
  const showSchedules = scheduledOutfits === true || (schedulesReadOnly && (schedules?.length ?? 0) > 0);

  const createSetting = useCreateNotificationSetting();
  const updateSetting = useUpdateNotificationSetting();
  const deleteSetting = useDeleteNotificationSetting();
  const testSetting = useTestNotificationSetting();

  const createSchedule = useCreateSchedule();
  const updateSchedule = useUpdateSchedule();
  const deleteSchedule = useDeleteSchedule();

  const [testingId, setTestingId] = useState<string | null>(null);
  const [deleteConfirm, setDeleteConfirm] = useState<{ type: 'channel' | 'schedule'; id: string } | null>(null);

  const handleCreateChannel = async (data: ChannelFormData): Promise<void> => {
    try {
      await createSetting.mutateAsync(data);
      toast.success(t('channels.channelAdded'));
    } catch (error: unknown) {
      toast.error(describe(error, t('channels.addFailed')));
      throw error; // Re-throw so dialog knows it failed
    }
  };

  const handleCreateSchedule = async (data: ScheduleFormData): Promise<void> => {
    try {
      await createSchedule.mutateAsync(data);
      toast.success(t('schedule.scheduleAdded'));
    } catch (error: unknown) {
      toast.error(describe(error, t('schedule.addFailed')));
      throw error; // Re-throw so dialog knows it failed
    }
  };

  const handleTest = async (id: string) => {
    setTestingId(id);
    try {
      await testSetting.mutateAsync(id);
      toast.success(t('channels.testSent'));
    } catch (error: unknown) {
      toast.error(describe(error, t('channels.testFailed')));
    } finally {
      setTestingId(null);
    }
  };

  const handleToggleChannel = async (id: string, enabled: boolean) => {
    try {
      await updateSetting.mutateAsync({ id, data: { enabled } });
      toast.success(enabled ? t('channels.channelEnabled') : t('channels.channelDisabled'));
    } catch (error: unknown) {
      toast.error(describe(error, t('updateFailed')));
    }
  };

  const handleToggleSchedule = async (id: string, enabled: boolean) => {
    try {
      await updateSchedule.mutateAsync({ id, data: { enabled } });
      toast.success(enabled ? t('schedule.scheduleEnabled') : t('schedule.scheduleDisabled'));
    } catch (error: unknown) {
      toast.error(describe(error, t('updateFailed')));
    }
  };

  const handleToggleDayBefore = async (id: string, notify_day_before: boolean) => {
    try {
      await updateSchedule.mutateAsync({ id, data: { notify_day_before } });
      toast.success(notify_day_before ? t('schedule.willNotifyDayBefore') : t('schedule.willNotifySameDay'));
    } catch (error: unknown) {
      toast.error(describe(error, t('updateFailed')));
    }
  };

  const handleDeleteConfirmed = async () => {
    if (!deleteConfirm) return;

    try {
      if (deleteConfirm.type === 'channel') {
        await deleteSetting.mutateAsync(deleteConfirm.id);
        toast.success(t('channels.channelDeleted'));
      } else {
        await deleteSchedule.mutateAsync(deleteConfirm.id);
        toast.success(t('schedule.scheduleDeleted'));
      }
    } catch (error: unknown) {
      toast.error(describe(error, t('deleteFailed')));
    } finally {
      setDeleteConfirm(null);
    }
  };

  return (
    <div className="space-y-8">
      <div>
        <h1 className="text-2xl font-bold tracking-tight">{t('title')}</h1>
        <p className="text-muted-foreground">
          {t('subtitle')}
        </p>
      </div>

      {/* Notification Channels */}
      <Card>
        <CardHeader>
          <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <CardTitle className="flex items-center gap-2">
                <Settings2 className="h-5 w-5" />
                {t('channels.title')}
              </CardTitle>
              <CardDescription>
                {t('channels.description')}
              </CardDescription>
            </div>
            <AddChannelDialog onAdd={handleCreateChannel} isLoading={createSetting.isPending} userEmail={userProfile?.email} />
          </div>
        </CardHeader>
        <CardContent>
          {loadingSettings ? (
            <div className="space-y-4">
              <Skeleton className="h-24" />
              <Skeleton className="h-24" />
            </div>
          ) : settings?.length === 0 ? (
            <div className="text-center py-8 text-muted-foreground">
              <Bell className="h-12 w-12 mx-auto mb-4 opacity-50" />
              <p>{t('channels.noChannels')}</p>
              <p className="text-sm">{t('channels.noChannelsDesc')}</p>
            </div>
          ) : (
            <div className="grid gap-4 sm:grid-cols-2">
              {settings?.map((setting) => (
                <ChannelCard
                  key={setting.id}
                  setting={setting}
                  testing={testingId === setting.id}
                  onTest={() => handleTest(setting.id)}
                  onToggle={(enabled) => handleToggleChannel(setting.id, enabled)}
                  onDelete={() => setDeleteConfirm({ type: 'channel', id: setting.id })}
                />
              ))}
            </div>
          )}
        </CardContent>
      </Card>

      {/* Schedules */}
      {showSchedules && (
        <Card>
          <CardHeader>
            <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
              <div>
                <CardTitle className="flex items-center gap-2">
                  <Clock className="h-5 w-5" />
                  {t('schedule.title')}
                </CardTitle>
                <CardDescription>
                  {schedulesReadOnly ? t('schedule.aiOff') : t('schedule.description')}
                </CardDescription>
              </div>
              {!schedulesReadOnly && (
                <AddScheduleDialog
                  onAdd={handleCreateSchedule}
                  isLoading={createSchedule.isPending}
                />
              )}
            </div>
          </CardHeader>
          <CardContent>
            {loadingSchedules ? (
              <div className="space-y-4">
                <Skeleton className="h-16" />
                <Skeleton className="h-16" />
              </div>
            ) : schedules?.length === 0 ? (
              <div className="text-center py-8 text-muted-foreground">
                <Calendar className="h-12 w-12 mx-auto mb-4 opacity-50" />
                <p>{t('schedule.noSchedules')}</p>
                <p className="text-sm">{t('schedule.noSchedulesDesc')}</p>
              </div>
            ) : (
              <div className="space-y-3">
                {DAY_KEYS.map((day) => {
                  const daySchedules = schedules?.filter((s) => s.day_of_week === day.value) || [];
                  if (daySchedules.length === 0) return null;
                  return daySchedules.map((schedule) => (
                    <ScheduleCard
                      key={schedule.id}
                      schedule={schedule}
                      onToggle={(enabled) => handleToggleSchedule(schedule.id, enabled)}
                      onToggleDayBefore={(notify_day_before) => handleToggleDayBefore(schedule.id, notify_day_before)}
                      onDelete={() => setDeleteConfirm({ type: 'schedule', id: schedule.id })}
                      readOnly={schedulesReadOnly}
                    />
                  ));
                })}
              </div>
            )}
          </CardContent>
        </Card>
      )}

      {/* Delete Confirmation Dialog */}
      <AlertDialog open={!!deleteConfirm} onOpenChange={(open) => !open && setDeleteConfirm(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {deleteConfirm?.type === 'channel' ? t('channels.deleteConfirm.title') : t('schedule.deleteConfirm.title')}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {deleteConfirm?.type === 'channel'
                ? t('channels.deleteConfirm.description')
                : t('schedule.deleteConfirm.description')}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{tc('cancel')}</AlertDialogCancel>
            <AlertDialogAction
              onClick={handleDeleteConfirmed}
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
            >
              {deleteSetting.isPending || deleteSchedule.isPending ? (
                <>
                  <Loader2 className="h-4 w-4 animate-spin mr-2" />
                  {tc('deleting')}
                </>
              ) : (
                tc('delete')
              )}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
