export const FAILED_UPDATE_COPY =
  'The last update did not start properly. An older version could lose newer chats. Keep your profile and recovery files together. Check for a newer update or contact support. Do not downgrade.'

// Only these host-authored COLLIE_FATAL messages should stop boot retries.
// Never show arbitrary process output in the recovery screen.
export function profileRecoveryMessage(error: string): string | undefined {
  if (error.startsWith('This profile is already open.')) {
    return 'This profile is already open. Close the other Collie window and restart Collie.'
  }
  if (error.startsWith('This profile was rolled back.')) {
    return 'This profile was rolled back. Keep the profile and recovery files together and contact support before reopening it.'
  }
  if (error.startsWith("I couldn't verify your chat history.") ||
      error.startsWith('This profile may contain new chats.')) {
    return "I couldn't verify your chat history. Close Collie and reopen this profile with the original account. Keep the profile and recovery files together. Do not downgrade or replace the database. If this continues, contact support."
  }
  return undefined
}
