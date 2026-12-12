import { useEffect, useState } from 'react';
import {
  View,
  Text,
  TextInput,
  TouchableOpacity,
  FlatList,
  ActivityIndicator,
  RefreshControl,
} from 'react-native';
import { SafeAreaView } from 'react-native-safe-area-context';
import { Ionicons } from '@expo/vector-icons';
import { getWins, createWin } from '../services/wins';
import { useColors } from '../theme/colors';
import Button from '../components/ui/Button';
import EmptyState from '../components/ui/EmptyState';
import VoiceCaptureButton from '../components/VoiceCaptureButton';

type Win = {
  id: string;
  description: string;
  created_at: string;
};

const LOAD_ERROR = "Couldn't load your wins. Pull down to try again.";
const SAVE_ERROR = "Couldn't save that win. Check your connection and try again.";

export default function WinLogScreen({ navigation }: any) {
  const colors = useColors();
  const [wins, setWins] = useState<Win[]>([]);
  const [streak, setStreak] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [newWin, setNewWin] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [saveFailed, setSaveFailed] = useState(false);

  async function load() {
    setLoadFailed(false);
    try {
      const data = await getWins();
      setWins(data.wins);
      setStreak(data.streak);
    } catch (err) {
      console.log('load wins error:', err);
      setLoadFailed(true);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load();
  }, []);

  async function handleRefresh() {
    setRefreshing(true);
    try {
      await load();
    } finally {
      setRefreshing(false);
    }
  }

  async function handleAddWin() {
    if (!newWin.trim() || submitting) return;
    setSubmitting(true);
    setSaveFailed(false);
    try {
      await createWin(newWin.trim());
      setNewWin('');
      await load(); // reload so streak recalculates against the real new row
    } catch (err) {
      console.log('createWin error:', err);
      setSaveFailed(true);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <SafeAreaView style={{ flex: 1, backgroundColor: colors.background }} edges={['top']}>
      <View style={{ flexDirection: 'row', alignItems: 'center', paddingHorizontal: 20, paddingTop: 8, paddingBottom: 12 }}>
        <TouchableOpacity
          onPress={() => navigation.goBack()}
          hitSlop={12}
          accessibilityRole="button"
          accessibilityLabel="Back"
          style={{ marginRight: 12 }}
        >
          <Ionicons name="arrow-back" size={24} color={colors.text} />
        </TouchableOpacity>
        <Text accessibilityRole="header" style={{ color: colors.text, fontSize: 22, fontWeight: '800' }}>
          Wins
        </Text>
      </View>

      <FlatList
        data={wins}
        keyExtractor={(item) => item.id}
        contentContainerStyle={{ paddingHorizontal: 20, paddingBottom: 32, flexGrow: 1 }}
        keyboardShouldPersistTaps="handled"
        refreshControl={
          <RefreshControl refreshing={refreshing} onRefresh={handleRefresh} tintColor={colors.primary} />
        }
        ListHeaderComponent={
          <>
            <View
              style={{
                flexDirection: 'row',
                alignItems: 'center',
                backgroundColor: colors.successSoft,
                borderWidth: 1,
                borderColor: colors.border,
                borderRadius: 16,
                padding: 16,
                marginBottom: 16,
              }}
            >
              <View
                style={{
                  width: 44,
                  height: 44,
                  borderRadius: 14,
                  backgroundColor: colors.surface,
                  alignItems: 'center',
                  justifyContent: 'center',
                  marginRight: 12,
                }}
              >
                <Ionicons name="flame-outline" size={22} color={colors.success} />
              </View>
              <View style={{ flex: 1 }}>
                <Text style={{ color: colors.text, fontSize: 17, fontWeight: '800' }}>
                  {streak}-day streak
                </Text>
                <Text style={{ color: colors.textMuted, fontSize: 12, marginTop: 2 }}>
                  Log a win every day to keep it going.
                </Text>
              </View>
            </View>

            <View
              style={{
                backgroundColor: colors.surface,
                borderWidth: 1,
                borderColor: colors.border,
                borderRadius: 16,
                padding: 14,
                marginBottom: 8,
              }}
            >
              <TextInput
                value={newWin}
                onChangeText={setNewWin}
                placeholder="Today's small win..."
                placeholderTextColor={colors.textMuted}
                maxLength={280}
                multiline
                style={{
                  color: colors.text,
                  fontSize: 15,
                  minHeight: 44,
                  textAlignVertical: 'top',
                }}
              />
              <View style={{ alignSelf: 'flex-start', marginTop: 10 }}>
                <VoiceCaptureButton onTranscript={setNewWin} />
              </View>
              <TouchableOpacity
                onPress={handleAddWin}
                disabled={submitting || !newWin.trim()}
                accessibilityRole="button"
                accessibilityLabel="Log win"
                style={{
                  marginTop: 10,
                  backgroundColor: colors.primary,
                  borderRadius: 12,
                  paddingVertical: 12,
                  alignItems: 'center',
                  opacity: submitting || !newWin.trim() ? 0.5 : 1,
                }}
              >
                {submitting ? (
                  <ActivityIndicator size="small" color="#FFFFFF" />
                ) : (
                  <Text style={{ color: '#fff', fontWeight: '700' }}>Log win</Text>
                )}
              </TouchableOpacity>
            </View>

            {saveFailed ? (
              <Text
                accessibilityRole="alert"
                style={{ color: colors.danger, fontSize: 13, marginBottom: 10 }}
              >
                {SAVE_ERROR}
              </Text>
            ) : null}

            {loading ? (
              <ActivityIndicator style={{ marginTop: 24 }} color={colors.primary} />
            ) : null}

            {loadFailed && !loading ? (
              <View style={{ alignItems: 'center', marginTop: 24 }}>
                <Text style={{ color: colors.textMuted, textAlign: 'center' }}>{LOAD_ERROR}</Text>
                <View style={{ marginTop: 12, minWidth: 160 }}>
                  <Button label="Try again" onPress={handleRefresh} variant="secondary" size="sm" loading={refreshing} />
                </View>
              </View>
            ) : null}
          </>
        }
        renderItem={({ item }) => (
          <View
            style={{
              backgroundColor: colors.surface,
              borderWidth: 1,
              borderColor: colors.border,
              borderRadius: 14,
              padding: 14,
              marginBottom: 8,
              flexDirection: 'row',
              alignItems: 'center',
            }}
          >
            <Ionicons name="trophy-outline" size={20} color={colors.accent} />
            <View style={{ flex: 1, marginLeft: 12 }}>
              <Text style={{ color: colors.text, fontSize: 15 }}>{item.description}</Text>
              <Text style={{ color: colors.textMuted, fontSize: 12, marginTop: 2 }}>
                {new Date(item.created_at).toLocaleDateString(undefined, {
                  weekday: 'short',
                  month: 'short',
                  day: 'numeric',
                })}
              </Text>
            </View>
          </View>
        )}
        ListEmptyComponent={
          !loading && !loadFailed ? (
            <EmptyState
              icon="trophy-outline"
              title="No wins yet"
              message="Small progress counts. Log your first win above."
            />
          ) : null
        }
      />
    </SafeAreaView>
  );
}
