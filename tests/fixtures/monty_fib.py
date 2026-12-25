"""Monty-compatible fixture: functions, loops, comprehension and print."""


def fib(n):
    a, b = 0, 1
    for _ in range(n):
        a, b = b, a + b
    return a


values = [fib(i) for i in range(10)]
print("smartpy-fixture", values[-1], sum(values))
