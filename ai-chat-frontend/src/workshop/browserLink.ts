import { Capacitor } from '@capacitor/core';

// Android routes an ordinary external link through its native browser intent.
export const browserLinkProps = () =>
  Capacitor.isNativePlatform() ? {} : { target: '_blank', rel: 'noopener noreferrer' };
