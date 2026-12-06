import { expect, test } from "@playwright/test";

test("native GPU preview preserves a one-voxel spur, island and gap from both sides", async ({page}) => {
  await page.goto("/");
  const samples = await page.evaluate(async () => {
    const THREE = await import("/node_modules/three/build/three.module.js");
    const {voxelSurface} = await import("/src/features/viewer/voxelPreview.ts");
    const nx = 161, ny = 12, nz = 5;
    const labels = new Uint8Array(Math.ceil(nx * ny * nz / 4));
    function put(x:number,y:number,z:number,id:number) {
      const i=(z*ny+y)*nx+x;
      labels[i>>2] |= id << ((i%4)*2);
    }
    for(let z=0;z<nz;z++) for(let y=0;y<ny;y++) for(let x=0;x<100;x++) put(x,y,z,1);
    for(let x=100;x<=125;x++) put(x,3,2,1);
    put(159,8,0,1); put(159,8,4,2);
    const renderer = new THREE.WebGLRenderer();
    const scene = new THREE.Scene();
    const group = voxelSurface({shape:[nz,ny,nx],spacing:[3,2,1],
      data:btoa(String.fromCharCode(...labels))},renderer.capabilities.maxTextureSize);
    group.scale.y=-1; scene.add(group);
    const width=652,height=108, target=new THREE.WebGLRenderTarget(width,height);
    const eye = new THREE.Vector3(80,-11,6);
    const camera = new THREE.OrthographicCamera(-81.5,81.5,13.5,-13.5,0.1,500);
    renderer.setRenderTarget(target);
    const output: number[][]=[];
    for(const direction of [1,-1]){
      camera.position.copy(eye);camera.position.z+=100*direction;
      camera.lookAt(eye);camera.updateMatrixWorld();
      renderer.render(scene,camera);
      const side:number[]=[];
      for(const [x,y,z] of [[60,5,2],[121,3,2],[121,4,2],[159,8,2],[158,8,2]]){
        const v=new THREE.Vector3(x,-y*2,z*3).project(camera), pixel=new Uint8Array(4);
        renderer.readRenderTargetPixels(target,Math.floor((v.x+1)*width/2),Math.floor((v.y+1)*height/2),1,1,pixel);
        side.push(pixel[1]>pixel[0]?1:pixel[0]>0?2:0);
      }
      output.push(side);
    }
    group.userData.releaseMaterials(); target.dispose();renderer.dispose();
    return output;
  });
  expect(samples).toEqual([[1,1,0,2,0],[1,1,0,1,0]]);
});
