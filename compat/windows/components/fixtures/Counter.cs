// Compile against each framework separately, never run during metadata tests.
using System;
public static class Counter {
    public static int Main(string[] args) {
        Console.WriteLine(args.Length);
        return 0;
    }
}
