export const FAILED_UPDATE_COPY =
  'The last update did not start properly. An older version could lose newer chats. Keep your profile and recovery files together. Check for a newer update or contact support. Do not downgrade.'

export const INSTALL_REPAIR_COPY =
  'A required part of Collie is missing or damaged. Close Collie and run the official installer for this version or a newer one. Keep your profile and chats in place.'

// Only known installation errors and host-authored profile messages stop retries.
// Never show arbitrary process output in the recovery screen.
export function profileRecoveryMessage(error: string): string | undefined {
  if (error === 'I could not verify the bundled Node runtime. Please repair Collie.' ||
      error === 'Python core not found next to the app.') {
    return INSTALL_REPAIR_COPY
  }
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
