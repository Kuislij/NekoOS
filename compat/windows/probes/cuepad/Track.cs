using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;

[assembly: DefaultDllImportSearchPaths(DllImportSearchPath.System32)]

namespace CuePad
{
    // One ordinary PCM file. This exercise deliberately uses bytes, not a media decoder.
    internal sealed class Track : IDisposable
    {
        private const uint Mapper = 0xffffffff;
        private const uint Bytes = 4;
        private readonly byte[] audio;
        private readonly uint headerSize = (uint)Marshal.SizeOf(typeof(Header));
        private IntPtr wave;
        private IntPtr samples;
        private IntPtr header;
        private bool prepared;
        private long origin;

        public readonly int Rate;
        public readonly string Hash;
        public int Length { get { return audio.Length; } }
        public long Elapsed { get { return (Stopwatch.GetTimestamp() - origin) * 1000000 / Stopwatch.Frequency; } }

        [StructLayout(LayoutKind.Sequential, Pack = 2)]
        private struct Format
        {
            public ushort Encoding, Channels;
            public uint Rate, BytesPerSecond;
            public ushort Block, Bits, Extra;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct Header
        {
            public IntPtr Buffer;
            public uint Length, Recorded;
            public UIntPtr User;
            public uint Flags, Loops;
            public IntPtr Next;
            public UIntPtr Reserved;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct Time
        {
            public uint Unit, Offset, Extra;
        }

        [DllImport("winmm.dll", ExactSpelling = true)]
        private static extern uint waveOutOpen(out IntPtr h, uint id, ref Format format,
                                                IntPtr notify, UIntPtr context, uint flags);
        [DllImport("winmm.dll", ExactSpelling = true)]
        private static extern uint waveOutPrepareHeader(IntPtr h, IntPtr p, uint size);
        [DllImport("winmm.dll", ExactSpelling = true)]
        private static extern uint waveOutWrite(IntPtr h, IntPtr p, uint size);
        [DllImport("winmm.dll", ExactSpelling = true)]
        private static extern uint waveOutGetPosition(IntPtr h, ref Time result, uint size);
        [DllImport("winmm.dll", ExactSpelling = true)]
        private static extern uint waveOutPause(IntPtr h);
        [DllImport("winmm.dll", ExactSpelling = true)]
        private static extern uint waveOutReset(IntPtr h);
        [DllImport("winmm.dll", ExactSpelling = true)]
        private static extern uint waveOutUnprepareHeader(IntPtr h, IntPtr p, uint size);
        [DllImport("winmm.dll", ExactSpelling = true)]
        private static extern uint waveOutClose(IntPtr h);

        public Track(string file)
        {
            using (var stream = File.OpenRead(file))
            using (var input = new BinaryReader(stream))
            {
                if (stream.Length < 48 || stream.Length > 32 * 1024 * 1024 ||
                    input.ReadUInt32() != 0x46464952 || input.ReadUInt32() != stream.Length - 8 ||
                    input.ReadUInt32() != 0x45564157 || input.ReadUInt32() != 0x20746d66 ||
                    input.ReadUInt32() != 16 || input.ReadUInt16() != 1 || input.ReadUInt16() != 2)
                    throw new InvalidDataException("Нужен обычный WAV, стерео PCM16.");
                Rate = input.ReadInt32();
                if ((Rate != 44100 && Rate != 48000) || input.ReadInt32() != 4 * Rate ||
                    input.ReadUInt16() != 4 || input.ReadUInt16() != 16 ||
                    input.ReadUInt32() != 0x61746164 || input.ReadUInt32() != stream.Length - 44 ||
                    stream.Length % 4 != 0)
                    throw new InvalidDataException("Ожидается WAV с частотой 44,1 или 48 кГц.");
                audio = input.ReadBytes((int)stream.Length - 44);
                if (audio.Length != stream.Length - 44) throw new EndOfStreamException();
                stream.Position = 0;
                using (var sha = SHA256.Create())
                    Hash = BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
            }
        }

        private static void Check(uint status, string operation)
        {
            if (status != 0) throw new InvalidOperationException(operation + " (" + status + ")");
        }

        public int Start()
        {
            if (wave != IntPtr.Zero) throw new InvalidOperationException("Уже запущено воспроизведение.");
            var format = new Format { Encoding = 1, Channels = 2, Block = 4, Bits = 16,
                                      Rate = (uint)Rate, BytesPerSecond = (uint)Rate * 4 };
            Check(waveOutOpen(out wave, Mapper, ref format, IntPtr.Zero, UIntPtr.Zero, 0), "waveOutOpen");
            samples = Marshal.AllocHGlobal(Length);
            Marshal.Copy(audio, 0, samples, Length);
            header = Marshal.AllocHGlobal((int)headerSize);
            Marshal.StructureToPtr(new Header { Buffer = samples, Length = (uint)Length }, header, false);
            Check(waveOutPrepareHeader(wave, header, headerSize), "waveOutPrepareHeader");
            prepared = true;
            origin = Stopwatch.GetTimestamp();
            Check(waveOutWrite(wave, header, headerSize), "waveOutWrite");
            return Position();
        }

        public int Position()
        {
            var value = new Time { Unit = Bytes };
            Check(waveOutGetPosition(wave, ref value, (uint)Marshal.SizeOf(typeof(Time))), "waveOutGetPosition");
            if (value.Unit != Bytes || value.Offset > Length || value.Offset % 4 != 0)
                throw new InvalidDataException("Неверная позиция в байтах.");
            return (int)value.Offset;
        }

        public int Pause()
        {
            Check(waveOutPause(wave), "waveOutPause");
            return Position();
        }

        public void Dispose()
        {
            if (wave != IntPtr.Zero)
            {
                Check(waveOutReset(wave), "waveOutReset");
                if (prepared)
                {
                    Check(waveOutUnprepareHeader(wave, header, headerSize), "waveOutUnprepareHeader");
                    prepared = false;
                }
                Check(waveOutClose(wave), "waveOutClose");
                wave = IntPtr.Zero;
            }
            if (header != IntPtr.Zero) Marshal.FreeHGlobal(header);
            if (samples != IntPtr.Zero) Marshal.FreeHGlobal(samples);
            header = samples = IntPtr.Zero;
        }
    }
}
