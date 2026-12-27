#define SIZE 4+1
class Animal { U8 legs; I64 age; };
class Cat : Animal { U8 name[8]; Cat *next; I16 tiny; };
union Bits { U32 all; U8 b[4]; };

I64 Fib(I64 n) { if (n < 2) return n; return Fib(n - 1) + Fib(n - 2); }
U0 Greet(U8 *who="World", I64 n=2) { "Hello %s x%d\n", who, n; }
I64 Six(I64 a, I64 b, I64 c, I64 d, I64 e, I64 f) { return a+b*10+c*100+d*1000+e*10000+f*100000; }
I64 calls;
I64 Mid() { calls++; return 5; }
U8 *Grade(I64 n) {
  switch (n) {
    case 90...100: return "A";
    case 80...89: return "B";
    case -5: return "neg";
    default: return "F";
  }
}
extern I64 Odd(I64 n);
I64 Even(I64 n) { if (!n) return 1; return Odd(n - 1); }
I64 Odd(I64 n) { if (!n) return 0; return Even(n - 1); }
I8 Narrow(I64 n) { return n; }
U0 Big() { U8 b[20000]; b[0] = 7; b[19999] = 8; "big %d\n", b[0] + b[19999]; }

"fib %d\n", Fib(20);
Greet; Greet(, 7); Greet("Terry");
"six %d\n", Six(1, 2, 3, 4, 5, Six(6, 0, 0, 0, 0, 0));
"prec %d %d %d\n", 1 + 2 << 3, 6 & 3 + 1, 2 | 1 * 4;
"size %d\n", SIZE * 2;
"chain %d %d %d\n", 1 < Mid < 10, 1 < Mid < 3, calls;
"%s %s %s %s\n", Grade(95), Grade(80), Grade(-5), Grade(3);
"even %d %d\n", Even(10), Even(7);
"narrow %d\n", Narrow(200);
Big;

Cat c, *p = &c;
MemSet(p, 0, sizeof(Cat));
p->legs = 4; p->age = -3; StrCpy(p->name, "Niko"); p->next = p; p->tiny = 40000;
"cat %d %d %s %d size %d\n", c.legs, p->next->next->age, c.name, c.tiny, sizeof(Cat);
Bits u; u.all = 0x11223344; "union %x %x\n", u.b[0], u.b[3];

I64 grid[3][4], i, j, sum = 0;
for (i = 0; i < 3; i++) for (j = 0; j < 4; j++) grid[i][j] = i * 10 + j;
for (i = 0; i < 3; i++) sum += grid[i][3];
"grid %d %d\n", sum, &grid[2][0] - &grid[0][0];
U16 list[4] = {1, 2, 3, 65535}, *q = list;
q += 2; "list %d %d %d\n", *q++, *q--, *q;
i = 5; i <<= 2; i ^= 1; i %= 8; "ops %d %d %d\n", i, i++ + ++i, -7 / 2;
i = -7; j = 2; "div %d %d %d\n", i / j, i % j, i >> 1;
U64 h = -1; "unsigned %u %d %x\n", h / 2, h > 5, h >> 60;
"logic %d %d %d %d\n", 1 && 0, 0 || 3, 1 ^^ 1, !5;
i = 0; while (TRUE) { if (++i == 9) break; } do i--; while (i > 4); "loops %d\n", i;
"fmt [%5d] [%-5d] [%05d] [%X] [%c] %%\n", 42, 42, -42, 255, 'AB';
'O'; 'K'; '\n';
