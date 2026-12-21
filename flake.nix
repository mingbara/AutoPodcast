{
  description = "AutoPodcast development environment";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-25.11";

  outputs = { nixpkgs, ... }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
    in {
      devShells = forAllSystems (pkgs: let
        shell = extraPackages: pkgs.mkShell {
          packages = with pkgs; [ python312 uv ffmpeg git pyright ] ++ extraPackages;
          # uv must use the interpreter pinned by this shell, not download one.
          UV_PYTHON = "${pkgs.python312}/bin/python3.12";
          UV_PYTHON_DOWNLOADS = "never";
          # Native Python wheels such as CTranslate2 may need these runtime libraries.
          LD_LIBRARY_PATH = pkgs.lib.makeLibraryPath [ pkgs.stdenv.cc.cc.lib pkgs.zlib ];
        };
      in {
        default = shell [];
        services = shell [ pkgs.postgresql_17 pkgs.openssl ];
      });
    };
}
