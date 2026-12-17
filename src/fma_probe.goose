import std;
import math;
import os;
import binary;

fn main() {
    var data: u8[>..] = [];
    var out: u8[>..] = [];
    read_stdin(data);
    assert(data.len%36 == 0);
    for row in data.len/36 {
        let at = row*36;
        let a = binary::f64_of_bits(binary::u64le(data,at));
        let b = binary::f64_of_bits(binary::u64le(data,at+8));
        let c = binary::f64_of_bits(binary::u64le(data,at+16));
        binary::write_u64le(out,binary::bits_of_f64(mul_add(a,b,c)));
        let x = binary::f32_of_bits(binary::u32le(data,at+24));
        let y = binary::f32_of_bits(binary::u32le(data,at+28));
        let z = binary::f32_of_bits(binary::u32le(data,at+32));
        binary::write_u32le(out,binary::bits_of_f32(mul_add(x,y,z)));
    }
    write_stdout(out);
}
