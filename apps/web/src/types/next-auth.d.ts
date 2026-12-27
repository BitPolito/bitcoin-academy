import 'next-auth';
import 'next-auth/jwt';

declare module 'next-auth' {
  interface Session {
    user: {
      id?: string;
      email?: string | null;
      name?: string | null;
      image?: string | null;
      accessToken?: string;
      role?: string;
      displayName?: string | null;
    };
    error?: string;
    accessTokenExpires?: number;
  }

  interface User {
    accessToken?: string;
    refreshToken?: string;
    /** Lifetime of the access token, in seconds. */
    expiresIn?: number;
    role?: string;
    displayName?: string | null;
  }
}

declare module 'next-auth/jwt' {
  interface JWT {
    accessToken?: string;
    refreshToken?: string;
    role?: string;
    displayName?: string | null;
    accessTokenExpires?: number;
    /** In milliseconds. */
    accessTokenLifetime?: number;
    error?: string;
  }
}
