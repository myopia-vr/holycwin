#link <kernel32>
extern "c" U0 ExitProcess(U32 code);
extern "c" U8 *GetStdHandle(I32 which);
extern "c" I32 WriteFile(U8 *file, U8 *buf, U32 len, U32 *written, U8 *overlapped);
extern "c" U8 *GetProcessHeap();
extern "c" U8 *HeapAlloc(U8 *heap, U32 flags, U64 size);
extern "c" I32 HeapFree(U8 *heap, U32 flags, U8 *ptr);
extern "c" U64 GetTickCount64();
extern "c" U0 Sleep(U32 ms);

U8 *MAlloc(I64 size)
{
  return HeapAlloc(GetProcessHeap, 0, size);
}

U8 *CAlloc(I64 size)
{
  return HeapAlloc(GetProcessHeap, 8, size);
}

U0 Free(U8 *ptr)
{
  if (ptr) HeapFree(GetProcessHeap, 0, ptr);
}

U8 *MemCpy(U8 *dst, U8 *src, I64 cnt)
{
  I64 i;
  for (i = 0; i < cnt; i++) dst[i] = src[i];
  return dst;
}

U8 *MemSet(U8 *dst, I64 val, I64 cnt)
{
  I64 i;
  for (i = 0; i < cnt; i++) dst[i] = val;
  return dst;
}

I64 StrLen(U8 *st)
{
  U8 *p = st;
  while (*p) p++;
  return p - st;
}

I64 StrCmp(U8 *a, U8 *b)
{
  while (*a && *a == *b) {
    a++;
    b++;
  }
  return *a - *b;
}

U8 *StrCpy(U8 *dst, U8 *src)
{
  MemCpy(dst, src, StrLen(src) + 1);
  return dst;
}

I64 ToLower(I64 ch)
{
  if ('A' <= ch <= 'Z') return ch + 32;
  return ch;
}

I64 StrICmp(U8 *a, U8 *b)
{
  while (*a && ToLower(*a) == ToLower(*b)) {
    a++;
    b++;
  }
  return ToLower(*a) - ToLower(*b);
}

U0 StrCpyLen(U8 *dst, I64 cap, U8 *src, I64 len)
{
  if (len > cap - 1) len = cap - 1;
  MemCpy(dst, src, len);
  dst[len] = 0;
}

I64 Str2I64(U8 *st)
{
  I64 n = 0;
  Bool neg = *st == '-';
  if (neg) st++;
  while ('0' <= *st <= '9') n = n * 10 + (*st++ - '0');
  if (neg) return -n;
  return n;
}

I64 AbsI64(I64 n)
{
  if (n < 0) return -n;
  return n;
}

I64 ClampI64(I64 n, I64 lo, I64 hi)
{
  if (n < lo) return lo;
  if (n > hi) return hi;
  return n;
}

I64 StrPrintJoin(U8 *dst, I64 cap, U8 *fmt, I64 argc, I64 *argv)
{
  I64 out = 0, arg = 0, width, len, i, base, alpha, ch;
  Bool zero, left, neg;
  U64 val;
  U8 digits[32], *st;

  while (ch = *fmt++) {
    if (ch != '%') {
      if (out < cap - 1) dst[out++] = ch;
      goto next;
    }
    zero = left = FALSE;
    while (*fmt == '0' || *fmt == '-') {
      if (*fmt++ == '0') zero = TRUE;
      else left = TRUE;
    }
    width = 0;
    while ('0' <= *fmt <= '9') width = width * 10 + (*fmt++ - '0');
    ch = *fmt;
    if (!ch) goto done;
    fmt++;
    if (ch == '%') {
      if (out < cap - 1) dst[out++] = '%';
      goto next;
    }
    val = 0;
    if (arg < argc) val = argv[arg++];

    neg = FALSE;
    base = 10;
    alpha = 'a' - 10;
    st = digits;
    len = 0;
    switch (ch) {
      case 's':
        st = val(U8 *);
        if (!st) st = "(null)";
        len = StrLen(st);
        zero = FALSE;
        break;
      case 'c':
        while (val) {
          digits[len++] = val & 255;
          val >>= 8;
        }
        zero = FALSE;
        break;
      case 'X':
        alpha = 'A' - 10;
        base = 16;
        goto number;
      case 'x':
      case 'p':
        base = 16;
        goto number;
      case 'd':
        if (val(I64) < 0) {
          neg = TRUE;
          val = -val(I64);
        }
      case 'u':
number:
        st = digits + 32;
        do {
          i = val % base;
          val /= base;
          st--;
          if (i < 10) *st = '0' + i;
          else *st = alpha + i;
          len++;
        } while (val);
        break;
      default:
        digits[0] = '?';
        len = 1;
    }

    width -= len + neg;
    if (neg && zero && out < cap - 1) dst[out++] = '-';
    if (!left) while (width > 0) {
      width--;
      if (out < cap - 1) {
        if (zero) dst[out] = '0';
        else dst[out] = ' ';
        out++;
      }
    }
    if (neg && !zero && out < cap - 1) dst[out++] = '-';
    for (i = 0; i < len; i++)
      if (out < cap - 1) dst[out++] = st[i];
    while (width-- > 0)
      if (out < cap - 1) dst[out++] = ' ';
next:
  }
done:
  if (cap > 0) dst[out] = 0;
  return out;
}

I64 StrPrint(U8 *dst, I64 cap, U8 *fmt, ...)
{
  return StrPrintJoin(dst, cap, fmt, argc, argv);
}

U0 Print(U8 *fmt, ...)
{
  U8 buf[4096];
  U32 written;
  I64 len = StrPrintJoin(buf, sizeof(buf), fmt, argc, argv);
  WriteFile(GetStdHandle(-11), buf, len, &written, NULL);
}

U0 PutChars(U64 ch)
{
  Print("%c", ch);
}
