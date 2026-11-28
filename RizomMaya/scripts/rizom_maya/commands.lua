-- Executed by the installed RizomUV. Lua array positions are 1-based, native IDs are 0-based.
local function task(name, args)
    local r = assert(_G["Zom" .. name], name)(args)
    if type(r) == "table" then
        if r.Error then error(name .. ": " .. tostring(r.Error.Msg or r.Error.Code)) end
        if r.BijectionFailedIslandIDs and #r.BijectionFailedIslandIDs > 0 then
            error(name .. ": could not unfold " .. #r.BijectionFailedIslandIDs .. " island(s)")
        end
    end
    return r
end

local function select_ids(prim, ids)
    assert(#ids > 0, "Empty " .. prim .. " selection")
    task("Select", {PrimType=prim, WorkingSet="Visible", ResetBefore=true, Select=true,
                    List=true, EdgesAsPolyEdgeIDs=prim=="Edge", IDs=ids})
end

local function mapped(list, indices)
    local out, seen = {}, {}
    for _,i in ipairs(list) do
        local id = assert(indices[i+1], "Face corner index mismatch")
        if not seen[id] then out[#out+1] = id; seen[id] = true end
    end
    return out
end

local function check(a,b)
    assert(#a==#b, "Native topology count differs from Maya")
    for i=1,#a do assert(a[i]==b[i], "Native polygon order differs from Maya") end
end

local constraints = {edge_h="EdgeH", edge_v="EdgeV", edge_a="EdgeA", edge_clear="UnConstrainEdge",
                     pin="Pin", unpin="UnPin", unpin_all="UnPin"}
local rotations = {left=90, right=-90, half=180}

return function(q, input, output, arrangement)
    local mode = q.mode
    local automatic = mode=="sharp" or mode=="mosaic"
    local from_xyz = automatic or q.seam_reset
    local file = {Path=input}
    file[from_xyz and "XYZ" or "XYZUVW"] = true
    task("Load", {File=file})
    if #q.sizes>0 then
        check(q.sizes, ZomGet("Lib.Mesh.PolygonSizes"))
        check(q.xyz, ZomGet("Lib.MeshUncut.PolygonVertIDs"))
    end
    local native = (#q.corners>0 or #q.pins>0) and ZomGet("Lib.Mesh.PolygonVertIDs") or {}
    local islands = #q.shells>0 and mapped(q.shells, ZomGet("Lib.Mesh.PolyIDToIslandIDs")) or {}
    local verts = mapped(q.corners, native)
    local groups = not from_xyz and not q.auto_options and arrangement.restore_groups(q,task,mapped) or {}
    local response = "uv"
    local function constrain(prim,ids,how)
        select_ids(prim, ids)
        task("Constrain",{PrimType=prim, WorkingSet="Visible", Mode=how})
    end
    local function solve(action,whole)
        local prim = whole and "Island" or "Vertex"
        if not whole then select_ids(prim,verts) end
        local args = {PrimType=prim, WorkingSet="Visible", Iterations=q.iterations, ProcessSelection=not whole}
        if #q.pins>0 and not from_xyz then args.PinMapName="Pin" end
        task(action,args)
    end
    local function pack(whole, selection)
        if whole then
            task("IslandGroups",{Mode="SetMultiTileLayout",GroupPath="RootGroup",TileColumns=q.columns,TileRows=q.rows})
            task("IslandGroups",{Mode="DistributeInTilesEvenly",GroupPath="RootGroup",WorkingSet="Visible"})
        else
            assert(q.columns==1 and q.rows==1, "Partial packing supports one tile; select the complete meshes for UDIM distribution")
            select_ids("Island",selection or islands)
        end
        task("Pack",{RootGroup="RootGroup", WorkingSet=whole and "Visible" or "Visible&Selected",
                     Translate=true, LayoutScalingMode=whole and 2 or 0, MapResolution=q.resolution,
                     MarginSize=q.margin/q.resolution, PaddingSize=q.spacing/q.resolution})
    end
    if not from_xyz then
        for _,kind in ipairs({"EdgeH","EdgeV","EdgeA"}) do
            if q.constraints[kind] then constrain("Edge",q.constraints[kind],kind) end
        end
        if #q.pins>0 then constrain("Vertex",mapped(q.pins,native),"Pin") end
    end
    if constraints[mode] then
        local pin = mode=="pin" or mode=="unpin" or mode=="unpin_all"
        constrain(pin and "Vertex" or "Edge",pin and verts or q.edges,constraints[mode])
        return "marks"
    elseif mode=="sample" or mode=="density" then
        local a3, a2 = 0, 0
        for _,id in ipairs(islands) do
            local path = "Lib.Mesh.Islands." .. id
            local xyz,uv = ZomEval(path..".GetAreaXYZ"), ZomEval(path..".GetAreaUVW")
            assert(xyz>0 and uv>0,"Island has zero area")
            a3,a2 = a3+xyz,a2+uv
            if mode=="density" then
                local ratio = q.density/(q.resolution*math.sqrt(uv/xyz))
                task("Deform",{PrimType="Island",WorkingSet="Visible",IDs={id},CenterMode="BBox",
                               Transform={ratio,0,0, 0,ratio,0, 0,0,1}})
            end
        end
        if mode=="sample" then return string.format("%.14g",q.resolution*math.sqrt(a2/a3)) end
    elseif mode=="pack" then
        pack(q.full)
    elseif mode=="unfold" or mode=="optimize" then
        solve(mode=="unfold" and "Unfold" or "Optimize",q.full)
    elseif mode=="cut" or mode=="weld" then
        select_ids("Edge",q.edges)
        task(mode=="cut" and "Cut" or "Weld",{PrimType="Edge",WorkingSet="Visible"})
        if q.unfold_after_cut then solve("Unfold",true) end
    elseif q.auto_options then
        if q.smooth_weights then
            local uv_vertices, weights = ZomGet("Lib.Mesh.PolygonVertIDs"), {}
            for corner,geom in ipairs(q.xyz) do
                weights[uv_vertices[corner]+1]=q.smooth_weights[geom+1]
            end
            local zero, one, fractional = false, nil, false
            for i,value in ipairs(weights) do
                if value==0 then zero=true elseif value==1 then one=i else fractional=true end
            end
            if not fractional and not one then
                q.auto_options.Smooth=nil
            elseif not fractional and not zero then
                q.auto_options.Smooth.MapName=nil
            else
                -- The 2022 Lua bridge infers an integer vector from a binary mask.
                -- This double rounds to exactly 1 at Maya vertex-color precision.
                if not fractional then weights[one]=1-1e-12 end
                task("Load",{Data={Maps={MayaAutoSmooth={PrimType="Vertex",Size=1,DefaultValue=0,
                                                         MinValue=0,MaxValue=1,Data=weights}}}})
            end
        end
        if not q.full then
            select_ids("Island",islands)
            task("Hide",{PrimType="Island",Isolate=true,UseSelection=true})
        end
        local pick=task("Select",{PrimType="Edge",WorkingSet="Visible",ResetBefore=true,Select=true,
                                  Auto=q.auto_options})
        local selected=ZomGet("Lib.Mesh.SelectedPolyEdgeIDs")
        if mode=="seam_select" then return "edges|"..table.concat(selected,",") end
        if #selected>0 then task("Cut",{PrimType="Edge",WorkingSet="Visible"}) end
        local cached=pick and pick.Auto and pick.Auto.UVW
        if cached and cached.UVWs and #cached.UVWs>0 then
            task("Load",{Data={CoordsUVWPartial=cached}})
        else
            local params=q.auto_unfold
            params.PrimType="Island"; params.WorkingSet="Visible"
            if not from_xyz and #q.pins>0 then params.PinMapName="Pin" end
            task("Unfold",params)
        end
        if not q.full then task("Hide",{PrimType="Island",Show=true,UseAll=true}) end
        if mode=="seam_pack" then
            local ids=not q.full and mapped(q.seam_faces,ZomGet("Lib.Mesh.PolyIDToIslandIDs")) or nil
            pack(q.full,ids)
        end
    elseif automatic then
        local pick = mode=="sharp" and {SharpEdges={AngleMin=q.angle}} or
                     {QuasiDevelopable={Developability=0.6,IslandPolyNBMin=1},HandleCutter=true,
                      PipesCutter=true,StretchLimiter={},Quality=0.6}
        task("Select",{PrimType="Edge",WorkingSet="Visible",ResetBefore=true,Select=true,Auto=pick})
        task("Cut",{PrimType="Edge",WorkingSet="Visible"})
        solve("Unfold",true)
        if q.pack_after then pack(true) end
    elseif mode=="macro" then
        assert(loadfile(q.macro))()
    elseif mode:match("^topo_") then
        response=arrangement.topo(q,islands,task,select_ids,mapped)
        if response=="nomatch" or mode=="topo_select" then return response end
    elseif q.native then
        arrangement.deform(q,islands,verts,groups,task,select_ids)
    elseif rotations[mode] or mode=="custom" then
        local prim,ids=q.as_islands and "Island" or "Vertex",q.as_islands and islands or verts
        select_ids(prim,ids)
        local angle = math.rad(rotations[mode] or q.rotation)
        local c,s = math.cos(angle),math.sin(angle)
        task("Deform",{PrimType=prim,WorkingSet=prim=="Island" and "Visible&Selected" or "Visible",
                       CenterMode="BBox",Transform={c,-s,0, s,c,0, 0,0,1}})
    else error("Unknown action: " .. tostring(mode)) end
    task("Save",{File={Path=output,UVWProps=false}})
    return response
end
