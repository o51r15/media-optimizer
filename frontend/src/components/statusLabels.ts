/** `kind` of a video that is left out (from the server), or its status: what the label says and what it means. */
export const MEANING: Record<string, { label: string; help: string }> = {
  eligible: { label: 'Ready to convert', help: 'Converting this video should free up space. Tick it and press Convert to choose the quality.' },
  dolby_vision: { label: 'Dolby Vision', help: 'Not converted on its own, because this profile would lose the Dolby Vision part. H.265 in an MKV file with the same picture size keeps it. To convert it anyway, tick it here and press Convert.' },
  needs_review: { label: 'Your call', help: 'Left out of automatic batches so you can check it first. Tick it and press Convert if you want to convert it anyway.' },
  unreadable: { label: 'Can\'t be read', help: 'The app could not read this file. It may be damaged or incomplete. Try playing it, then scan the library again.' },
  profile: { label: 'Doesn\'t suit the profile', help: 'The quality profile of this library cannot convert this video without losing something. Tick it and press Convert to choose another one.' },
  no_convert: { label: 'Left alone', help: 'The quality profile of this library is set to leave videos as they are.' },
  small_gain: { label: 'No savings expected', help: 'The estimated output is at least as large as the original. You can still choose to convert.' },
  small_file: { label: 'Small file', help: 'This file is below the smallest size set for the library, so it is left alone.' },
  rejected: { label: 'Original kept', help: 'An earlier conversion was declined or rejected under the previous savings rule. Tick it and press Convert to try again with other choices.' },
  tested: { label: 'Test run done', help: 'Only a test run. This video itself was not changed.' },
  converted: { label: 'Converted', help: 'This video was converted before, so it is left alone.' },
  queued: { label: 'In the queue', help: 'Waiting for its turn. See the Conversion Queue page.' },
  converting: { label: 'Converting', help: 'Being worked on now. See the Conversion Queue page.' },
  review_required: { label: 'Waiting for your approval', help: 'The converted version is ready. Compare and approve it on the Review Required page.' },
  failed: { label: 'Failed', help: 'Check History for the failure and the location of any recovery files before retrying.' },
  discovered: { label: 'Not checked yet', help: 'Scan the library to check this video.' },
  cancelled: { label: 'Cancelled', help: 'This conversion was cancelled and the original was not changed.' },
}
for (const s of ['preparing', 'verifying', 'replacing']) MEANING[s] = MEANING.converting
MEANING.completed = MEANING.converted

export const SUB_STATUS_LABEL: Record<string, string> = {
  review_required: 'Waiting for approval',
  needs_review: 'Needs attention',
  failed: 'Failed',
  queued: 'Waiting',
  syncing: 'In progress',
  applying: 'Saving',
  synced: 'Synced',
  in_sync: 'In sync',
  not_found: 'Nothing found',
  reported: 'Reported',
  rejected: 'Rejected',
}
